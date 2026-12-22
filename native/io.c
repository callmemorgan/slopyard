#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "dirs.h"
#include "backup.h"
#include <aio.h>
#include <limits.h>
#include <openssl/evp.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/resource.h>

int yard_validate(int blobs, int fd, const char *id);
int yard_preview(int fd, const char *id);
int yard_layout(int blobs, int snapshots, const char *id);
char yard_link_kind(const char *target, size_t depth);

static void init(const char *store, const char *root)
{
    int fd = separate_directory(store, root, true);
    /* Validate both entries before creating either. */
    int blobs = find_directory(fd, "blobs");
    int snapshots = find_directory(fd, "snapshots");
    close(blobs < 0 ? make_directory(fd, "blobs") : blobs);
    close(snapshots < 0 ? make_directory(fd, "snapshots") : snapshots);
    close(fd);
}

static int regular(int parent, const char *name, struct stat *st)
{
    int fd = openat(parent, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    if (fd < 0)
        err(1, "%s", name);
    if (fstat(fd, st) < 0)
        err(1, "%s", name);
    if (!S_ISREG(st->st_mode))
        errx(1, "%s is not a regular file", name);
    return fd;
}

static void check_unchanged(int fd, const struct stat *before)
{
    struct stat after;
    if (fstat(fd, &after) < 0)
        err(1, "stat input");
    if (before->st_dev != after.st_dev || before->st_ino != after.st_ino ||
        before->st_size != after.st_size || before->st_mode != after.st_mode ||
        before->st_mtim.tv_sec != after.st_mtim.tv_sec ||
        before->st_mtim.tv_nsec != after.st_mtim.tv_nsec ||
        before->st_ctim.tv_sec != after.st_ctim.tv_sec ||
        before->st_ctim.tv_nsec != after.st_ctim.tv_nsec)
        errx(1, "file changed while reading");
}

/* Hash a stream or link target, optionally copying the same bytes to out. */
static void digest(int in, const char *target, int out, char hex[65])
{
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    if (!ctx || !EVP_DigestInit_ex(ctx, EVP_sha256(), NULL))
        errx(1, "cannot initialize SHA-256");
    char buf[65536];
    for (;;) {
        ssize_t n = target ? (ssize_t)strlen(target)
                           : TEMP_FAILURE_RETRY(read(in, buf, sizeof(buf)));
        if (n < 0)
            err(1, "read");
        if (!n)
            break;
        const char *p = target ? target : buf;
        if (!EVP_DigestUpdate(ctx, p, n))
            errx(1, "SHA-256 update failed");
        while (out >= 0 && n > 0) {
            ssize_t written = TEMP_FAILURE_RETRY(write(out, p, n));
            if (written <= 0)
                err(1, "write object");
            p += written;
            n -= written;
        }
        if (target)
            break;
    }
    unsigned char hash[32];
    if (!EVP_DigestFinal_ex(ctx, hash, NULL))
        errx(1, "SHA-256 finalization failed");
    EVP_MD_CTX_free(ctx);
    for (size_t i = 0; i < sizeof(hash); i++)
        sprintf(hex + 2 * i, "%02x", hash[i]);
}

static void finish_copy(struct yard_writes *writes, int fd, int dir, const char *id);

/* Files included in a transfer have already been named by Slop's graph
 * walker. A new inode in the destination keeps later runner writes local.
 * A negative destination is the layout check on a verified archive. */
void yard_member(int parent, const char *name, int dest, const char *target,
                 uintmax_t size, const char *expected, struct yard_writes *writes)
{
    struct stat st;
    int in = regular(parent, name, &st);
    if (st.st_nlink != 1 || (uintmax_t)st.st_size != size)
        errx(1, "linked or changed backup member: %s", name);
    if (dest >= 0) {
        bool object = strlen(target) == 64;
        mode_t mode = object ? 0400 : 0600;
        int out = openat(dest, target, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, mode);
        if (out < 0)
            err(1, "create backup member %s", name);
        char id[65];
        digest(in, NULL, out, id);
        check_unchanged(in, &st);
        if (strcmp(id, expected))
            errx(1, "backup member changed during copy: %s", name);
        /* Object copies already have names inside a private stage. State
         * and marker files must finish before the per-attempt dir sync. */
        finish_copy(object ? writes : NULL, out, -1, NULL);
    }
    close(in);
}

static int publish(int tmp, int dir, const char *id)
{
    int rc = linkat(tmp, "", dir, id, AT_EMPTY_PATH);
    if (rc < 0 && (errno == ENOENT || errno == EPERM)) {
        /* Older kernels require a capability for AT_EMPTY_PATH. */
        char path[64];
        snprintf(path, sizeof(path), "/proc/self/fd/%d", tmp);
        rc = linkat(AT_FDCWD, path, dir, id, AT_SYMLINK_FOLLOW);
    }
    return rc;
}

/* Large projects reuse most of their blobs. Verify an existing object
 * before syncing the disposable inode, and recheck after a racing link. */
static bool present(int dir, const char *id)
{
    struct stat st;
    if (fstatat(dir, id, &st, AT_SYMLINK_NOFOLLOW) < 0) {
        if (errno == ENOENT)
            return false;
        err(1, "inspect %s", id);
    }
    int existing = regular(dir, id, &st);
    char actual[65];
    digest(existing, NULL, -1, actual);
    check_unchanged(existing, &st);
    close(existing);
    if (strcmp(actual, id))
        errx(1, "corrupt object %s", id);
    return true;
}

/* Overlap only the disk waits. The caller alone validates bytes, links
 * finished objects and writes the index, in the original order. A pool
 * object keeps its anonymous inode until its own fsync succeeds. */
enum { WINDOW = 32 };

struct pending {
    struct aiocb io;
    int dir;
    char id[65];
};

struct yard_writes {
    struct pending items[WINDOW];
    unsigned first, used, capacity;
};

struct yard_writes *yard_begin_writes(void)
{
    struct rlimit limit;
    if (getrlimit(RLIMIT_NOFILE, &limit) || limit.rlim_cur < WINDOW + 64)
        return NULL;
    struct yard_writes *writes = calloc(1, sizeof *writes);
    if (writes)
        writes->capacity = WINDOW;
    return writes; /* NULL selects serial I/O. */
}

static void complete(int fd, int dir, const char *id)
{
    if (dir >= 0 && publish(fd, dir, id) < 0 && (errno != EEXIST || !present(dir, id)))
        err(1, "install %s", id);
    if (close(fd))
        err(1, "close finished object");
}

static void wait_first(struct yard_writes *writes)
{
    struct pending *item = &writes->items[writes->first];
    const struct aiocb *list[] = { &item->io };
    int status;
    while ((status = aio_error(&item->io)) == EINPROGRESS) {
        if (aio_suspend(list, 1, NULL) && errno != EINTR)
            err(1, "wait for object sync");
    }
    if (aio_return(&item->io) || status) {
        errno = status > 0 ? status : EIO;
        err(1, "sync copied object");
    }
    complete(item->io.aio_fildes, item->dir, item->id);
    writes->first = (writes->first + 1) % WINDOW;
    --writes->used;
}

void yard_finish_writes(struct yard_writes *writes)
{
    while (writes && writes->used)
        wait_first(writes);
    free(writes);
}

static void finish_copy(struct yard_writes *writes, int fd, int dir, const char *id)
{
    if (writes && writes->capacity) {
        if (writes->used == writes->capacity)
            wait_first(writes);
        struct pending *item = &writes->items[(writes->first + writes->used) % WINDOW];
        memset(item, 0, sizeof *item);
        item->io.aio_fildes = fd;
        item->io.aio_sigevent.sigev_notify = SIGEV_NONE;
        item->dir = dir;
        if (dir >= 0)
            memcpy(item->id, id, sizeof item->id);
        if (aio_fsync(O_SYNC, &item->io) == 0) {
            ++writes->used;
            return;
        }
        if (errno != EAGAIN && errno != ENOSYS)
            err(1, "start object sync");
        while (writes->used)
            wait_first(writes);
        writes->capacity = 0;
    }
    if (fsync(fd))
        err(1, "sync object");
    complete(fd, dir, id);
}

/* The caller syncs the destination directory before returning any IDs. */
static void install(int dir, int in, const char *target, const struct stat *file,
                    int dependencies, const char *expected, char id[65], struct yard_writes *writes)
{
    /* The inode stays unnamed until complete, even if the process is killed. */
    int tmp = openat(dir, ".", O_TMPFILE | O_RDWR, 0600);
    if (tmp < 0)
        err(1, "create object");
    digest(in, target, tmp, id);
    if (file)
        check_unchanged(in, file);
    /* A pinned file is compared while its copy is still unnamed. */
    if (expected && strcmp(id, expected))
        errx(1, "pinned file does not match its expected contents");
    if (dependencies >= 0) {
        int status = yard_validate(dependencies, tmp, id);
        if (status)
            errx(status, "%s", status == 3 ? "missing blob" : "invalid manifest or blob");
    }
    if (!present(dir, id)) {
        if (fchmod(tmp, 0400) < 0)
            err(1, "finish object");
        finish_copy(writes, tmp, dir, id);
        return;
    }
    close(tmp);
}

/* Reuse requires the bytes, length and file identity to check out. A
 * damaged published object must never be silently replaced. Transfer
 * sends file contents only if this scoped ID is missing at the receiver. */
bool yard_receive(int from, const char *name, int dest, const char *id, uintmax_t size,
                  bool plan, bool existing, struct yard_writes *writes)
{
    struct stat st;
    if (fstatat(from, name, &st, AT_SYMLINK_NOFOLLOW) || !S_ISREG(st.st_mode) ||
        st.st_nlink != 1 || (uintmax_t)st.st_size != size)
        errx(1, "linked or changed transfer input: %s", name);
    bool have = dest >= 0 && present(dest, id);
    if (have) {
        yard_member(dest, id, -1, NULL, size, id, NULL);
    } else if (existing) {
        errx(1, "missing published object: %s", id);
    } else if (!plan) {
        int in = regular(from, name, &st);
        if (st.st_nlink != 1 || (uintmax_t)st.st_size != size)
            errx(1, "linked or changed transfer input: %s", name);
        char actual[65];
        install(dest, in, NULL, &st, -1, id, actual, writes);
        close(in);
    }
    return have;
}

/* A receiver installs the expanded bytes through the regular immutable
 * object path. A repeated delivery must never repair a published copy. */
void yard_pack_member(int dir, const char *id, bool existing)
{
    char actual[65];
    if (existing) {
        digest(STDIN_FILENO, NULL, -1, actual);
        if (strcmp(actual, id) || !present(dir, id))
            errx(1, "invalid repeated pack member");
        return;
    }
    install(dir, STDIN_FILENO, NULL, NULL, -1, id, actual, NULL);
    sync_dir(dir);
}

static void write_pack(const char *vault, const char *dest, const char *expected)
{
    const char *leaf;
    int parent = yard_destination(dest, vault, &leaf);
    int fd = openat(parent, ".", O_RDWR | O_TMPFILE, 0600);
    if (fd < 0)
        err(1, "create pack");
    char id[65];
    digest(STDIN_FILENO, NULL, fd, id);
    if (strcmp(id, expected))
        errx(1, "pack changed before publication");
    if (fchmod(fd, 0400) || fsync(fd) || publish(fd, parent, leaf) || close(fd))
        err(1, "publish pack");
    sync_dir(parent);
    close(parent);
    puts("ok");
}

/* Lexical checks for a whole batch run before any object is written. A
 * pin is "-" or the SHA-256 of the one classified name a batch may read. */
static void check_batch_path(const char *path, const char *pin)
{
    bool pinned = strcmp(pin, "-") != 0;
    if (pinned && (strlen(pin) != 64 || strspn(pin, "0123456789abcdef") != 64))
        errx(1, "invalid expected contents for %s", path);
    for (const char *p = path;;) {
        size_t n = strcspn(p, "/");
        bool last = !p[n];
        if (!n || (n == 1 && p[0] == '.') || (n == 2 && !memcmp(p, "..", 2)))
            errx(1, "invalid relative path");
        bool template = n == 12 && !memcmp(p, ".env.example", 12);
        bool secret = (n == 4 && !memcmp(p, ".env", 4)) || (n > 4 && !memcmp(p, ".env.", 5));
        if (secret && !(last && pinned && template))
            errx(1, "refusing classified path: %s", path);
        if (last) {
            if (pinned && !template)
                errx(1, "expected contents given for an ordinary path: %s", path);
            return;
        }
        p += n + 1;
    }
}

/* Consumes parent. Each component is opened without following links. */
static void put(int blobs, int parent, char *path, const char *pin, FILE *out,
                struct yard_writes *writes, bool preview, const char *expected)
{
    size_t depth = 0;
    for (const char *p = path; *p; p++)
        depth += *p == '/';
    char *name;
    for (;;) {
        name = strsep(&path, "/");
        if (!*name || !strcmp(name, ".") || !strcmp(name, ".."))
            errx(1, "invalid relative path");
        if (!path)
            break;
        int next = directory(parent, name);
        close(parent);
        parent = next;
    }
    struct stat st;
    if (fstatat(parent, name, &st, AT_SYMLINK_NOFOLLOW) < 0)
        err(1, "%s", name);
    char id[65];
    if (pin && !S_ISREG(st.st_mode))
        errx(1, "pinned path is not a regular file: %s", name);
    if (S_ISDIR(st.st_mode)) {
        if (expected && expected[0] != 'd')
            errx(1, "expected a different entry kind for %s", name);
        fputs("d -\n", out);
    } else if (S_ISREG(st.st_mode)) {
        int in = regular(parent, name, &st);
        char kind = st.st_mode & 0111 ? 'x' : 'f';
        if (pin && st.st_mode & 0111)
            errx(1, "pinned file is executable: %s", name);
        if (expected && expected[0] != kind)
            errx(1, "entry kind or mode changed: %s", name);
        if (preview) {
            digest(in, NULL, -1, id);
            check_unchanged(in, &st);
        } else {
            install(blobs, in, NULL, &st, -1, expected ? expected+2 : pin, id, writes);
        }
        close(in);
        fprintf(out, "%c %s\n", kind, id);
    } else if (S_ISLNK(st.st_mode)) {
        char target[PATH_MAX + 1];
        ssize_t n = readlinkat(parent, name, target, sizeof(target));
        if (n < 0)
            err(1, "%s", name);
        if (!n || n == sizeof(target) || target[0] == '/' || memchr(target, 0, n))
            errx(1, "invalid link target: %s", name);
        target[n] = '\0';
        char kind = yard_link_kind(target, depth);
        if (!kind)
            errx(1, "unsafe link target: %s", name);
        if (expected && expected[0] != kind)
            errx(1, "link kind changed: %s", name);
        if (preview)
            digest(-1, target, -1, id);
        else
            install(blobs, -1, target, NULL, -1, expected ? expected+2 : NULL, id, writes);
        fprintf(out, "%c %s\n", kind, id);
    } else {
        errx(1, "unsupported file type: %s", name);
    }
    close(parent);
}

static void put_all(int blobs, int root, int argc, char **argv, bool batch)
{
    bool preview = !strcmp(argv[1], "preview-batch");
    bool confirm = !strcmp(argv[1], "confirm-batch");
    if (batch) {
        for (int i = 4; i < argc; i += 2) {
            const char *value = argv[i+1];
            if (preview && strcmp(value, "-"))
                errx(1, "unexpected preview pin");
            if (confirm && strcmp(value, "d -") &&
                (strlen(value) != 66 || !strchr("fxlp", value[0]) || value[1] != ' ' ||
                 strspn(value+2, "0123456789abcdef") != 64))
                errx(1, "invalid reviewed entry");
            /* A reviewed output never grants a template exception. */
            check_batch_path(argv[i], confirm ? "-" : value);
        }
    }
    /* Nothing is reported unless every input succeeded and all directory
     * entries are durable. The legacy single-file verb uses the same path. */
    char *lines = NULL;
    size_t size = 0;
    FILE *out = open_memstream(&lines, &size);
    if (!out)
        err(1, "buffer results");
    /* Slop issues at most eight groups concurrently on a tree save. */
    struct yard_writes *writes = batch && !preview && argc >= 12 ? yard_begin_writes() : NULL;
    if (writes)
        writes->capacity = 4;
    for (int i = 4; i < argc; i += 2) {
        int parent = fcntl(root, F_DUPFD_CLOEXEC, 0);
        if (parent < 0)
            err(1, "%s", argv[3]);
        const char *pin = batch && !confirm && strcmp(argv[i + 1], "-") ? argv[i + 1] : NULL;
        put(blobs, parent, argv[i], pin, out, writes, preview, confirm ? argv[i+1] : NULL);
    }
    yard_finish_writes(writes);
    if (fclose(out) == EOF)
        err(1, "buffer results");
    if (!preview)
        sync_dir(blobs);
    if (fwrite(lines, 1, size, stdout) != size)
        err(1, "stdout");
    free(lines);
}

/* The caller supplies distinct IDs from verified layouts in one store.
 * Never cache them across calls or across source/checkpoint namespaces. */
static void check_contents(int blobs)
{
    size_t count = 0;
    char line[66];
    while (fgets(line, sizeof line, stdin)) {
        if (strlen(line) != 65 || line[64] != '\n' || strspn(line, "0123456789abcdef") != 64)
            errx(1, "invalid blob list");
        line[64] = 0;
        if (!present(blobs, line))
            errx(3, "missing blob %s", line);
        count++;
    }
    if (ferror(stdin))
        err(1, "read blob list");
    printf("%zu\n", count);
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "preview-manifest")) {
        int fd = memfd_create("yard-preview", MFD_CLOEXEC);
        if (fd < 0)
            err(1, "stage preview metadata");
        char id[65];
        digest(STDIN_FILENO, NULL, fd, id);
        if (yard_preview(fd, id))
            errx(1, "invalid proposed tree");
        close(fd);
        puts(id);
        return fflush(stdout) || ferror(stdout) ? 1 : 0;
    }
    if ((argc == 4 && !strcmp(argv[1], "layout")) || (argc == 3 && !strcmp(argv[1], "check-contents"))) {
        int store = directory(AT_FDCWD, argv[2]);
        int blobs = directory(store, "blobs");
        if (argc == 4) {
            int snapshots = directory(store, "snapshots");
            int code = yard_layout(blobs, snapshots, argv[3]);
            if (code)
                errx(code, "invalid snapshot layout or link");
            close(snapshots);
            puts(argv[3]);
        } else {
            check_contents(blobs);
        }
        close(blobs);
        close(store);
        return fflush(stdout) || ferror(stdout) ? 1 : 0;
    }
    if (argc == 4 && !strcmp(argv[1], "pack-check")) {
        const char *leaf;
        close(yard_destination(argv[3], argv[2], &leaf));
        puts("ok");
        return fflush(stdout) ? 1 : 0;
    }
    if (argc == 5 && !strcmp(argv[1], "pack-write")) {
        write_pack(argv[2], argv[3], argv[4]);
        return fflush(stdout) ? 1 : 0;
    }
    if (argc >= 2 && !strncmp(argv[1], "private-", 8))
        return yard_private(argc, argv);
    if (argc >= 2 && !strncmp(argv[1], "pool-", 5))
        return yard_pool(argc, argv);
    if (argc >= 2 && (!strncmp(argv[1], "backup-", 7) || !strncmp(argv[1], "restore-", 8)))
        return yard_backup(argc, argv);
    bool initializing = argc == 4 && !strcmp(argv[1], "init");
    bool putting = argc == 5 && !strcmp(argv[1], "put");
    bool batching = argc >= 6 && !(argc & 1) &&
        (!strcmp(argv[1], "put-batch") || !strcmp(argv[1], "preview-batch") || !strcmp(argv[1], "confirm-batch"));
    bool sealing = argc == 3 && !strcmp(argv[1], "seal");
    bool storing = argc == 3 && !strcmp(argv[1], "blob");
    bool opening = argc == 3 && !strcmp(argv[1], "open");
    bool hashing = argc == 2 && !strcmp(argv[1], "hash");
    if (!initializing && !putting && !batching && !sealing && !storing && !opening && !hashing)
        errx(1, "usage: yard-io init STORE ROOT | put STORE ROOT RELPATH | "
                "put-batch STORE ROOT RELPATH EXPECTED [RELPATH EXPECTED ...] | "
                "seal STORE | blob STORE | open STORE | hash");

    if (hashing) {
        char id[65];
        digest(STDIN_FILENO, NULL, -1, id);
        puts(id);
    } else if (sealing || storing || opening) {
        int store = directory(AT_FDCWD, argv[2]);
        int snapshots = directory(store, "snapshots");
        int blobs = directory(store, "blobs");
        if (!opening) {
            char id[65];
            install(sealing ? snapshots : blobs, STDIN_FILENO, NULL, NULL,
                    sealing ? blobs : -1, NULL, id, NULL);
            sync_dir(sealing ? snapshots : blobs);
            puts(id);
        }
        close(blobs);
        close(snapshots);
        close(store);
    } else {
        int root = directory(AT_FDCWD, argv[3]);
        if (initializing) {
            init(argv[2], argv[3]);
            close(root);
        } else {
            int store = directory(AT_FDCWD, argv[2]);
            check_location(argv[3], argv[2], false);
            int blobs = directory(store, "blobs");
            put_all(blobs, root, argc, argv, batching);
            close(root);
            close(blobs);
            close(store);
        }
    }
    if (fflush(stdout) == EOF || ferror(stdout))
        err(1, "stdout");
    return 0;
}
