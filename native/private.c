/* Keep plaintext on the two explicit file boundaries. Slop owns version
 * identity, history, transfer and selection. Only encrypted bytes cross
 * its subprocess interface, which may spool input to a temporary file. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "dirs.h"
#include "backup.h"
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>

#define MAGIC "yard-config-v1\n"
#define AGE "age-encryption.org/v1\n"
#define MAX_FILES 64
#define MAX_PLAIN (512 * 1024)
#define MAX_CIPHER (1024 * 1024 - 128)

static bool valid_id(const char *s)
{
    return strlen(s) == 64 && strspn(s, "0123456789abcdef") == 64;
}

static void write_all(int fd, const void *p, size_t size)
{
    const char *data = p;
    while (size) {
        ssize_t n = TEMP_FAILURE_RETRY(write(fd, data, size));
        if (n <= 0)
            err(1, "write private data");
        data += n;
        size -= n;
    }
}

static void read_exact(int fd, void *data, size_t size)
{
    for (size_t i = 0; i < size;) {
        ssize_t n = TEMP_FAILURE_RETRY(read(fd, (char *)data + i, size - i));
        if (n <= 0)
            errx(1, "truncated private data");
        i += n;
    }
}

static void read_all(int fd, void *data, size_t size)
{
    read_exact(fd, data, size);
    char extra;
    if (TEMP_FAILURE_RETRY(read(fd, &extra, 1)) != 0)
        errx(1, "unexpected private data");
}

static void write_pointer(int dir, const char *next)
{
    if (unlinkat(dir, ".state.tmp", 0) && errno != ENOENT)
        err(1, "clear interrupted private selection");
    int fd = openat(dir, ".state.tmp", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0)
        err(1, "stage private version");
    write_all(fd, next, strlen(next));
    write_all(fd, "\n", 1);
    if (fsync(fd) || close(fd) || renameat(dir, ".state.tmp", dir, "state"))
        err(1, "select private version");
    sync_dir(dir);
}

/* Only acquire a fresh empty directory or an initialized private vault.
 * Serialize first use and compare-and-swap on the directory itself. */
static int metadata(const char *path, const char *other, bool writing)
{
    int root = other ? yard_vault(path, other, other, true) : directory(AT_FDCWD, path);
    struct stat st;
    if (fstat(root, &st) || st.st_uid != geteuid() || (st.st_mode & 0077))
        errx(1, "use an owner-only private vault");
    if (TEMP_FAILURE_RETRY(flock(root, writing ? LOCK_EX : LOCK_SH)))
        err(1, "lock private vault");
    DIR *entries = fdopendir(directory(root, "."));
    if (!entries)
        err(1, "inspect private vault");
    struct dirent *entry = next_entry(entries);
    if (entry && (strcmp(entry->d_name, PRIVATE_VAULT) || next_entry(entries)))
        errx(1, "expected a separate private vault");
    closedir(entries);
    /* Keep root locked until this short helper exits. */
    int dir = other ? make_directory(root, PRIVATE_VAULT) : directory(root, PRIVATE_VAULT);
    if (fstat(dir, &st) || st.st_uid != geteuid() || (st.st_mode & 0077))
        errx(1, "invalid private metadata directory");
    int blobs = other ? make_directory(dir, "blobs") : directory(dir, "blobs");
    int snapshots = other ? make_directory(dir, "snapshots") : directory(dir, "snapshots");
    DIR *unused = fdopendir(snapshots);
    if (!unused || next_entry(unused))
        errx(1, "unexpected public snapshot in private vault");
    closedir(unused);
    if (other && fstatat(dir, "state", &st, AT_SYMLINK_NOFOLLOW) && errno == ENOENT) {
        /* Interrupted first use may be completed only before any version
         * was stored. A lost pointer must never look like empty history. */
        DIR *versions = fdopendir(blobs);
        if (!versions || next_entry(versions))
            errx(1, "missing private history pointer");
        closedir(versions);
        write_pointer(dir, "-");
    } else {
        close(blobs);
    }
    return dir;
}

static void current(int dir, char id[66])
{
    int fd = openat(dir, "state", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
        (st.st_size != 2 && st.st_size != 65))
        errx(1, "invalid private version pointer");
    read_all(fd, id, st.st_size);
    close(fd);
    size_t n = st.st_size - 1;
    if (id[n] != '\n')
        errx(1, "invalid private version pointer");
    id[n] = 0;
    if (n == 1 ? id[0] != '-' : !valid_id(id))
        errx(1, "invalid private version pointer");
}

static void select_version(const char *vault, const char *before, const char *next)
{
    int dir = metadata(vault, NULL, true);
    char id[66];
    current(dir, id);
    if (!valid_id(next) || strcmp(before, id))
        errx(1, "private history advanced, inspect current before retrying");
    write_pointer(dir, next);
    puts("ok");
}

static bool env_name(const char *s)
{
    return !strcmp(s, ".env") || !strncmp(s, ".env.", 5);
}

/* Check both caller-supplied names and all recovered names. No private
 * record can request an arbitrary restore, even with valid encryption. */
static void validate(const char *path, const char *previous)
{
    if (!*path || strlen(path) >= PATH_MAX || (previous && strcmp(previous, path) >= 0))
        errx(1, "invalid or repeated private path");
    char copy[PATH_MAX];
    strcpy(copy, path);
    char *rest = copy;
    while (rest) {
        const char *part = strsep(&rest, "/");
        if (!*part || strlen(part) > NAME_MAX || dot(part) || !strcmp(part, ".git") ||
            !strcmp(part, ".yard") || !strcmp(part, ".yard-runs") || !strcmp(part, PRIVATE_VAULT) ||
            !strcmp(part, ".yard-attempt-v1") || !strcmp(part, ".yard-runs-v1") ||
            (rest && env_name(part)) || (!rest && (!env_name(part) || !strcmp(part, ".env.example"))))
            errx(1, "expected private .env or .env.* files under ordinary directories");
    }
}

/* Open only real single-link files. The file descriptors keep the same
 * byte source even if a name is replaced during an operation. */
static int open_file(int dir, const char *path, struct stat *st)
{
    struct open_how how = {
        .flags = O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY,
        .resolve = RESOLVE_NO_SYMLINKS | (dir == AT_FDCWD ? 0 : RESOLVE_BENEATH)
    };
    int fd = syscall(SYS_openat2, dir, path, &how, sizeof how);
    if (fd < 0 || fstat(fd, st) || !S_ISREG(st->st_mode) || st->st_nlink != 1 ||
        st->st_size < 0 || st->st_size > MAX_PLAIN)
        errx(1, "expected a small single-link regular file without symlinks");
    return fd;
}

static int memory(void)
{
    int fd = memfd_create("yard-private", MFD_CLOEXEC);
    if (fd < 0)
        err(1, "allocate private memory file");
    return fd;
}

/* End-of-stream authenticates an age payload. Never release a partial
 * decryption. The trusted age executable takes a pinned file descriptor
 * for the recipient list or identity and has no interactive terminal. */
static int transform(const char *program, const char *key, int input, bool encrypt)
{
    struct stat st;
    int keys = open_file(AT_FDCWD, key, &st);
    if (!encrypt && (st.st_uid != geteuid() || (st.st_mode & 0077)))
        errx(1, "identity must be owned by this user and private");
    int output = memory();
    pid_t parent = getpid(), pid = fork();
    if (pid < 0)
        err(1, "start age");
    if (!pid) {
        int null = open("/dev/null", O_WRONLY | O_CLOEXEC);
        struct rlimit max = {MAX_CIPHER, MAX_CIPHER};
        if (setsid() < 0 || prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent ||
            setrlimit(RLIMIT_FSIZE, &max) || dup2(input, 0) < 0 || dup2(output, 1) < 0 ||
            dup2(null, 2) < 0 || dup2(keys, 3) < 0 || fcntl(3, F_SETFD, 0))
            _exit(126);
        char *const args[] = {(char *)program, encrypt ? "-e" : "-d", encrypt ? "-R" : "-i",
                              "/proc/self/fd/3", NULL};
        char *const env[] = {"PATH=/usr/bin:/bin", NULL};
        execve(program, args, env);
        _exit(127);
    }
    close(keys);
    int status;
    if (TEMP_FAILURE_RETRY(waitpid(pid, &status, 0)) != pid ||
        !WIFEXITED(status) || WEXITSTATUS(status))
        errx(1, "age %s failed, check the executable and key material", encrypt ? "encryption" : "decryption");
    if (lseek(output, 0, SEEK_SET) != 0)
        err(1, "rewind private stream");
    return output;
}

static size_t length(int fd, off_t limit)
{
    struct stat st;
    if (fstat(fd, &st) || st.st_size <= 0 || st.st_size > limit)
        errx(1, "invalid private payload size");
    return (size_t)st.st_size;
}

/* A selected recovery key can prove the new recipients work before
 * anything is installed. Keep both decrypted streams in memory. */
static void compare_plain(int plain, int reopened)
{
    size_t size = length(plain, MAX_PLAIN);
    if (length(reopened, MAX_PLAIN) != size || lseek(plain, 0, SEEK_SET) != 0)
        errx(1, "new private configuration differs");
    while (size) {
        char a[4096], b[4096];
        size_t n = size < sizeof a ? size : sizeof a;
        read_exact(plain, a, n);
        read_exact(reopened, b, n);
        if (memcmp(a, b, n))
            errx(1, "new private configuration differs");
        size -= n;
    }
}

static void encrypt_files(int plain, const char *program, const char *recipients, const char *confirm)
{
    length(plain, MAX_PLAIN);
    if (lseek(plain, 0, SEEK_SET) != 0)
        err(1, "rewind private configuration");
    int cipher = transform(program, recipients, plain, true);
    size_t size = length(cipher, MAX_CIPHER);
    if (confirm) {
        int checked = transform(program, confirm, cipher, false);
        compare_plain(plain, checked);
        close(checked);
        if (lseek(cipher, 0, SEEK_SET) != 0)
            err(1, "rewind verified ciphertext");
    }
    char *data = malloc(size);
    if (!data)
        err(1, "allocate encrypted buffer");
    read_all(cipher, data, size);
    if (size <= sizeof AGE - 1 || memcmp(data, AGE, sizeof AGE - 1))
        errx(1, "expected an age v1 payload");
    write_all(STDOUT_FILENO, data, size);
    close(cipher);
    free(data);
}

static void pack(const char *root, const char *previous, const char *program, const char *recipients,
                 int count, char **paths)
{
    if (count < 1 || count > MAX_FILES)
        errx(1, "expected 1 to 64 private files");
    int dir = directory(AT_FDCWD, root);
    int plain = memory();
    if (dprintf(plain, MAGIC "%s\n", previous) < 0)
        err(1, "private header");
    char *buf = malloc(MAX_PLAIN);
    if (!buf)
        err(1, "allocate private buffer");
    for (int i = 0; i < count; ++i) {
        validate(paths[i], i ? paths[i-1] : NULL);
        struct stat st, after;
        int fd = open_file(dir, paths[i], &st);
        if (st.st_mode & 0111)
            errx(1, "private configuration must be non-executable");
        write_all(plain, paths[i], strlen(paths[i])+1);
        if (dprintf(plain, "%zu%c", (size_t)st.st_size, 0) < 0 ||
            length(plain, MAX_PLAIN) + st.st_size > MAX_PLAIN)
            errx(1, "private configuration exceeds 512 KiB");
        read_all(fd, buf, st.st_size);
        if (fstat(fd, &after) || st.st_size != after.st_size ||
            st.st_ctim.tv_sec != after.st_ctim.tv_sec || st.st_ctim.tv_nsec != after.st_ctim.tv_nsec)
            errx(1, "private configuration changed during capture");
        close(fd);
        write_all(plain, buf, st.st_size);
    }
    close(dir);
    free(buf);
    encrypt_files(plain, program, recipients, NULL);
    close(plain);
}


struct file {
    const char *name;
    const char *data;
    size_t size;
};

/* Inner format: header, parent ID, then byte-ordered records. Each
 * record is a NUL-terminated path, decimal length, NUL and raw bytes. */
static int unpack(int plain, const char *previous, struct file files[MAX_FILES], char **buffer)
{
    size_t n = length(plain, MAX_PLAIN);
    char *data = malloc(n);
    if (!data)
        err(1, "allocate private input");
    *buffer = data;
    read_all(plain, data, n);
    char header[sizeof MAGIC + 66];
    int h = snprintf(header, sizeof header, MAGIC "%s\n", previous);
    if (h < 0 || n <= (size_t)h || memcmp(header, data, h))
        errx(1, "invalid private header or version parent");
    char *pos = data+h, *end = data+n;
    int count = 0;
    while (pos < end) {
        const char *name = pos;
        char *zero = memchr(pos, 0, end-pos);
        if (!zero || count == MAX_FILES)
            errx(1, "invalid private file list");
        validate(name, count ? files[count-1].name : NULL);
        pos = zero+1;
        zero = memchr(pos, 0, end-pos);
        if (!zero || zero == pos || zero-pos > 6 || (zero-pos > 1 && *pos == '0'))
            errx(1, "invalid private file length");
        size_t size = 0;
        for (; pos < zero; pos++) {
            if (*pos < '0' || *pos > '9')
                errx(1, "invalid private file length");
            size = size * 10 + (*pos-'0');
        }
        pos++;
        if (size > (size_t)(end-pos))
            errx(1, "truncated private file");
        files[count++] = (struct file){name, pos, size};
        pos += size;
    }
    return count;
}

/* The caller supplies the new version parent. Only the validated file
 * records are preserved. Never materialize the old configuration. */
static void reseal(const char *program, const char *recipients, const char *confirm,
                   const char *parent, const struct file *files, int count)
{
    int plain = memory();
    if (dprintf(plain, MAGIC "%s\n", parent) < 0)
        err(1, "write private header");
    for (int i = 0; i < count; ++i) {
        write_all(plain, files[i].name, strlen(files[i].name)+1);
        if (dprintf(plain, "%zu%c", files[i].size, 0) < 0)
            err(1, "write private record");
        write_all(plain, files[i].data, files[i].size);
    }
    encrypt_files(plain, program, recipients, confirm);
    close(plain);
}

static void materialize(int root, const struct file *file)
{
    int dir = dup(root);
    char copy[PATH_MAX];
    strcpy(copy, file->name);
    char *rest = copy, *leaf;
    while ((leaf = strsep(&rest, "/")) && rest) {
        int sub = make_directory(dir, leaf);
        close(dir);
        dir = sub;
    }
    int fd = openat(dir, leaf, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0)
        err(1, "create private configuration");
    write_all(fd, file->data, file->size);
    if (fsync(fd) || close(fd))
        err(1, "sync private configuration");
    sync_dir(dir);
    close(dir);
}

/* The standalone reader verifies the selected public snapshot before
 * private files are installed. It runs with all plaintext fds closed. */
static void public_tree(const char *store, const char *snapshot, const char *path)
{
    char *exe = realpath("/proc/self/exe", NULL), *reader;
    if (!exe || asprintf(&reader, "%s/yard-recover", dirname(exe)) < 0)
        err(1, "locate recovery tool");
    pid_t pid = fork();
    if (pid < 0)
        err(1, "start recovery");
    if (!pid) {
        int null = open("/dev/null", O_WRONLY | O_CLOEXEC);
        if (dup2(null, STDOUT_FILENO) < 0)
            _exit(126);
        execl(reader, reader, "restore", store, snapshot, path, (char *)NULL);
        _exit(127);
    }
    int status;
    if (TEMP_FAILURE_RETRY(waitpid(pid, &status, 0)) != pid ||
        !WIFEXITED(status) || WEXITSTATUS(status))
        errx(1, "public snapshot restore failed");
    free(exe);
    free(reader);
}

static int cleanup_parent = -1;
static char cleanup_name[sizeof ".yard-restore-" + 32];

static void discard(void)
{
    if (cleanup_parent >= 0)
        remove_private_tree(cleanup_parent, cleanup_name, true);
}

/* Export only the standalone encrypted root. A fresh sibling directory
 * prevents loose objects from an older history travelling with it. */
static void export_version(const char *vault, const char *dest, const char *id)
{
    const char *leaf;
    int parent = yard_destination(dest, vault, &leaf);
    char token[33];
    int stage = yard_stage(parent, true, token);
    snprintf(cleanup_name, sizeof cleanup_name, ".yard-restore-%s", token);
    cleanup_parent = parent;
    if (atexit(discard) || !strcmp(leaf, cleanup_name))
        errx(1, "cannot stage private export");
    int dir = make_directory(stage, PRIVATE_VAULT);
    int blobs = make_directory(dir, "blobs");
    close(make_directory(dir, "snapshots"));
    yard_pack_member(blobs, id, false);
    close(blobs);
    write_pointer(dir, id);
    close(dir);
    sync_dir(stage);
    close(stage);
    yard_publish(parent, cleanup_name, leaf, true);
    cleanup_parent = -1;
    close(parent);
}

static void restore(const char *vault, const char *dest, const char *store, const char *snapshot,
                    int count, const struct file *files)
{
    const char *leaf;
    int parent = yard_destination(dest, vault, &leaf);
    char *copy = strdup(dest);
    if (!copy)
        err(1, "copy destination");
    char *base = dirname(copy);
    if (store)
        check_location(store, base, true);
    char token[33];
    int stage = yard_stage(parent, true, token);
    snprintf(cleanup_name, sizeof cleanup_name, ".yard-restore-%s", token);
    cleanup_parent = parent;
    if (atexit(discard) || !strcmp(leaf, cleanup_name))
        errx(1, "cannot stage private restore");
    if (store) {
        char *path;
        if (asprintf(&path, "%s/%s/tree", base, cleanup_name) < 0)
            err(1, "construct restore path");
        public_tree(store, snapshot, path);
        free(path);
    } else if (mkdirat(stage, "tree", 0700))
        err(1, "create private tree");
    int root = directory(stage, "tree");
    if (fchmod(root, 0700))
        err(1, "make restore private");
    for (int i = 0; i < count; ++i)
        materialize(root, &files[i]);
    sync_dir(root);
    close(root);
    sync_dir(stage);
    if (renameat2(stage, "tree", parent, leaf, RENAME_NOREPLACE))
        err(1, "install private tree");
    close(stage);
    cleanup_parent = -1;
    if (unlinkat(parent, cleanup_name, AT_REMOVEDIR))
        err(1, "remove private stage");
    sync_dir(parent);
    close(parent);
    free(copy);
}

int yard_private(int argc, char **argv)
{
    umask(0077);
    const char *op = argv[1];
    if ((argc == 3 || argc == 4) && !strcmp(op, "private-head")) {
        int dir = metadata(argv[2], argc == 4 ? argv[3] : NULL, argc == 4);
        char id[66];
        current(dir, id);
        puts(id);
    } else if (argc == 5 && !strcmp(op, "private-select")) {
        select_version(argv[2], argv[3], argv[4]);
    } else if (argc == 5 && !strcmp(op, "private-export") && valid_id(argv[4])) {
        export_version(argv[2], argv[3], argv[4]);
        puts("ok");
    } else if (argc >= 6 && argv[2][0] == '/' && argv[3][0] == '/' &&
               (!strcmp(argv[4], "-") || valid_id(argv[4]))) {
        /* Never give a key path or plaintext to a general-purpose logger. */
        if (setrlimit(RLIMIT_CORE, &(struct rlimit){0, 0}))
            err(1, "disable private core dumps");
        if (argc >= 7 && !strcmp(op, "private-seal")) {
            check_location(argv[5], argv[3], false);
            pack(argv[5], argv[4], argv[2], argv[3], argc-6, argv+6);
        } else if (((argc == 6 || argc == 7 || argc == 9) && !strcmp(op, "private-open")) ||
                   ((argc == 8 || argc == 9) && !strcmp(op, "private-reseal") && argv[6][0] == '/' &&
                    (!strcmp(argv[7], "-") || valid_id(argv[7])) && (argc == 8 || argv[8][0] == '/'))) {
            check_location(argv[5], argv[3], false);
            int plain = transform(argv[2], argv[3], STDIN_FILENO, false);
            struct file files[MAX_FILES];
            char *buffer;
            int count = unpack(plain, argv[4], files, &buffer);
            close(plain);
            if (!strcmp(op, "private-reseal")) {
                check_location(argv[5], argv[6], false);
                if (argc == 9)
                    check_location(argv[5], argv[8], false);
                reseal(argv[2], argv[6], argc == 9 ? argv[8] : NULL, argv[7], files, count);
            } else {
                if (argc > 6)
                    restore(argv[5], argv[6], argc == 9 ? argv[7] : NULL, argc == 9 ? argv[8] : NULL,
                            count, files);
                puts("ok");
            }
            free(buffer);
        } else
            errx(1, "invalid private operation");
    } else
        errx(1, "invalid private arguments");
    if (fflush(stdout) || ferror(stdout))
        err(1, "private reply");
    return 0;
}
