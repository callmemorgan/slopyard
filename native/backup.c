/* Local, stopped-runner transfers. Slop computes the manifest from verified
 * roots. Only that stream (stdin) supplies names. A manifest found on disk
 * is compared byte for byte and never interpreted as instructions. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "dirs.h"
#include "backup.h"
#include <dirent.h>
#include <inttypes.h>
#include <openssl/rand.h>
#include <stdio.h>
#include <sys/file.h>

#define MAGIC "yard-backup-v1\n"
#define HEADER (sizeof(MAGIC) - 1 + 65 * 2)
#define STAGE ".yard-backup-"
#define RESTORE ".yard-restore-"
#define TOKEN 32

/* Always materialize the v1 store directories, even if empty. */
static const char *const layout[] = {
    "store", "store/blobs", "store/snapshots", "runs",
    "runs/.adoptions", "runs/.adoptions/blobs", "runs/.adoptions/snapshots",
    "runs/.checkpoints", "runs/.checkpoints/blobs", "runs/.checkpoints/snapshots",
};
#define DIRS (sizeof(layout) / sizeof(*layout))

static const char digits[] = "0123456789abcdef";

static bool hex(const char *text, size_t size)
{
    return strlen(text) == size && strspn(text, digits) == size;
}

static bool exists(int parent, const char *leaf)
{
    struct stat st;
    if (fstatat(parent, leaf, &st, AT_SYMLINK_NOFOLLOW) == 0)
        return true;
    if (errno != ENOENT)
        err(1, "check destination");
    return false;
}

static bool subdir(int fd, const char *name, struct stat *st)
{
    if (fstatat(fd, name, st, AT_SYMLINK_NOFOLLOW) == 0)
        return S_ISDIR(st->st_mode);
    if (errno != ENOENT)
        err(1, "inspect destination parent");
    return false;
}

/* A new entry inside another v1 layout can make its next inspection
 * fail, even if that layout has no relationship to this backup. */
static void check_parent(int dir)
{
    struct stat here, blobs, snapshots;
    if (fstat(dir, &here))
        err(1, "inspect destination directory");
    if (exists(dir, ".yard-runs-v1") || exists(dir, ".yard-attempt-v1") ||
        (exists(dir, "index") && exists(dir, "../" POOL)) ||
        (subdir(dir, "../" POOL, &blobs) && here.st_dev == blobs.st_dev && here.st_ino == blobs.st_ino) ||
        (subdir(dir, "blobs", &blobs) && subdir(dir, "snapshots", &snapshots)) ||
        (exists(dir, "manifest") && subdir(dir, "store", &blobs) && subdir(dir, "runs", &snapshots)) ||
        (subdir(dir, "../blobs", &blobs) && subdir(dir, "../snapshots", &snapshots) &&
         ((here.st_dev == blobs.st_dev && here.st_ino == blobs.st_ino) ||
          (here.st_dev == snapshots.st_dev && here.st_ino == snapshots.st_ino))))
        errx(1, "choose a destination outside existing Yard storage");
}

/* All path components, including the vault itself, must be real directories.
 * Reject an overlap before making even the last component. */
int yard_vault(const char *path, const char *store, const char *runs, bool create)
{
    int dir = find_directory(AT_FDCWD, path);
    if (dir < 0) {
        char *a = strdup(path), *b = strdup(path);
        if (!a || !b)
            err(1, "vault path");
        char *parent = dirname(a);
        int fd = directory(AT_FDCWD, parent);
        check_location(store, parent, true);
        check_location(runs, parent, true);
        check_parent(fd);
        outside_private(fd);
        if (exists(fd, POOL))
            errx(1, "cannot nest vaults in an incremental vault");
        if (create)
            dir = make_directory(fd, basename(b));
        close(fd);
        free(a);
        free(b);
        if (!create)
            return -1;
    }
    check_location(store, path, false);
    check_location(runs, path, false);
    check_parent(dir);
    return dir;
}

int yard_destination(const char *path, const char *vault, const char **leaf)
{
    char *copy = strdup(path);
    if (!copy)
        err(1, "restore destination");
    *leaf = strrchr(path, '/');
    *leaf = *leaf ? *leaf + 1 : path;
    if (!**leaf || !strcmp(*leaf, ".") || !strcmp(*leaf, ".."))
        errx(1, "expected a new restore directory");
    char *parent = dirname(copy);
    int dir = directory(AT_FDCWD, parent);
    if (vault)
        check_location(vault, parent, true);
    check_parent(dir);
    outside_private(dir);
    if (exists(dir, POOL))
        errx(1, "choose a destination outside the vault");
    free(copy);
    if (exists(dir, *leaf))
        errx(1, "restore destination already exists");
    return dir;
}

static void stage_name(char *name, const char *token, bool restore)
{
    if (!hex(token, TOKEN))
        errx(1, "invalid staging token");
    strcpy(name, restore ? RESTORE : STAGE);
    strcat(name, token);
}

int yard_stage(int parent, bool restore, char token[33])
{
    unsigned char bytes[TOKEN / 2];
    if (RAND_bytes(bytes, sizeof bytes) != 1)
        errx(1, "cannot name private stage");
    for (size_t i = 0; i < sizeof bytes; ++i)
        sprintf(token + 2*i, "%02x", bytes[i]);
    char name[sizeof(RESTORE) + TOKEN];
    stage_name(name, token, restore);
    if (mkdirat(parent, name, 0700) < 0)
        err(1, "create private stage");
    return directory(parent, name);
}

static int stage(int parent, bool restore, char *token)
{
    int fd = yard_stage(parent, restore, token);
    for (size_t i = 0; i < DIRS; ++i)
        if (mkdirat(fd, layout[i], 0700) < 0)
            err(1, "create %s", layout[i]);
    return fd;
}

static void finish_stage(int fd)
{
    for (size_t i = DIRS; i; --i) {
        int dir = directory(fd, layout[i-1]);
        sync_dir(dir);
        close(dir);
    }
    sync_dir(fd);
    close(fd);
}

static void header(char *data, char id[65])
{
    const size_t start = sizeof(MAGIC) - 1;
    if (fread(data, 1, HEADER, stdin) != HEADER || memcmp(data, MAGIC, start) ||
        data[start+64] != '\n' || data[HEADER-1] != '\n')
        errx(1, "invalid backup header");
    memcpy(id, data + start, 64);
    id[64] = 0;
    if (!hex(id, 64))
        errx(1, "invalid generation");
}

/* Storage paths consist solely of short ASCII components. Never put
 * source filenames into this protocol. They live inside v1 objects. */
static void member(char *line, int store, int runs, int out, struct yard_writes *writes)
{
    char *end = strchr(line, ' ');
    if (!end || (end-line) % 2 || end-line > 510)
        errx(1, "invalid transfer path");
    char path[256];
    size_t n = 0;
    for (const char *p = line; p < end; p += 2) {
        const char *a = strchr(digits, p[0]), *b = strchr(digits, p[1]);
        if (!a || !b)
            errx(1, "invalid transfer path hex");
        int c = (int)((a - digits) * 16 + (b - digits));
        if (!c || !strchr("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-", c))
            errx(1, "invalid transfer path byte");
        path[n++] = (char)c;
    }
    path[n] = 0;
    if (strstr(path, "//") || strstr(path, "/./") || strstr(path, "/../"))
        errx(1, "invalid transfer path component");
    int root;
    if (!strncmp(path, "store/", 6))
        root = store;
    else if (!strncmp(path, "runs/", 5))
        root = runs;
    else
        errx(1, "unexpected transfer root");

    char *leaf = strrchr(path, '/');
    *leaf++ = 0;
    if (!*leaf || !strcmp(leaf, ".") || !strcmp(leaf, ".."))
        errx(1, "invalid transfer name");
    char *num = end + 1;
    errno = 0;
    uintmax_t size = strtoumax(num, &end, 10);
    if (errno || num == end || *end != ' ' || !hex(end+1, 64))
        errx(1, "invalid transfer metadata");

    const char *sub = strchr(path, '/');
    int from = sub ? directory(root, sub+1) : root;
    int to = -1;
    if (out >= 0) {
        if (!strcmp(leaf, ".yard-attempt-v1") &&
            mkdirat(out, path, 0700) < 0 && errno != EEXIST)
            err(1, "create attempt directory");
        to = directory(out, path);
    }
    yard_member(from, leaf, to, leaf, size, end+1, writes);
    if (to >= 0) {
        /* The marker sorts before the state. Sync each attempt after its
         * last entry. The shared store directories are synced in bulk. */
        if (!strcmp(leaf, "state"))
            sync_dir(to);
        close(to);
    }
    if (sub)
        close(from);
}

static FILE *create_file(int dir, const char *name, mode_t mode)
{
    int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, mode);
    if (fd < 0)
        err(1, "create %s", name);
    FILE *file = fdopen(fd, "w");
    if (!file)
        err(1, "open %s", name);
    return file;
}

static void seal(FILE *file)
{
    if (fflush(file) || fsync(fileno(file)) || fclose(file))
        err(1, "sync transfer file");
}

static FILE *stored_manifest(int dir)
{
    int fd = openat(dir, "manifest", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_nlink != 1)
        errx(1, "expected a regular backup manifest");
    FILE *file = fdopen(fd, "r");
    if (!file)
        err(1, "open backup manifest");
    return file;
}

static void match(FILE *file, const char *expected, size_t n)
{
    char actual[1024];
    if (n > sizeof actual || fread(actual, 1, n, file) != n || memcmp(actual, expected, n))
        errx(1, "backup manifest mismatch");
}

static void members(const char *prefix, int store, int runs, int dest, FILE *readback, FILE *writeout)
{
    if (readback)
        match(readback, prefix, HEADER);
    if (writeout && fwrite(prefix, 1, HEADER, writeout) != HEADER)
        err(1, "write backup header");
    struct yard_writes *writes = dest >= 0 ? yard_begin_writes() : NULL;
    char line[1024];
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line);
        if (!n || line[n-1] != '\n')
            errx(1, "invalid backup entry");
        if (readback)
            match(readback, line, n);
        if (writeout && fwrite(line, 1, n, writeout) != n)
            err(1, "write backup inventory");
        line[n-1] = 0;
        member(line, store, runs, dest, writes);
    }
    if (ferror(stdin))
        err(1, "read backup inventory");
    if (readback && (fgetc(readback) != EOF || ferror(readback) || fclose(readback)))
        errx(1, "unexpected data in backup manifest");
    yard_finish_writes(writes);
    if (writeout)
        seal(writeout);
}

static void validate(int root, const char *prefix)
{
    DIR *dir = fdopendir(directory(root, "."));
    if (!dir)
        err(1, "read generation");
    struct dirent *entry;
    while ((entry = next_entry(dir))) {
        const char *n = entry->d_name;
        if (strcmp(n, "runs") && strcmp(n, "store") && strcmp(n, "manifest"))
            errx(1, "unexpected entry in generation");
    }
    closedir(dir);
    int store = directory(root, "store");
    int runs = directory(root, "runs");
    members(prefix, store, runs, -1, stored_manifest(root), NULL);
    close(store);
    close(runs);
}

static void prepare(int argc, char **argv, bool restore)
{
    if (argc != 5)
        errx(1, "expected three staging arguments");
    int parent, store, runs;
    char prefix[HEADER], id[65], token[TOKEN+1];
    if (!strcmp(argv[1], "restore-pool")) {
        const char *leaf;
        parent = yard_destination(argv[4], argv[2], &leaf);
        int vault = directory(AT_FDCWD, argv[2]);
        int out = stage(parent, true, token);
        yard_pool_restore(vault, argv[3], out);
        finish_stage(out);
        close(vault);
        close(parent);
        puts(token);
        return;
    }
    header(prefix, id);
    FILE *readback = NULL;
    if (restore) {
        const char *leaf;
        if (strcmp(argv[3], id))
            errx(1, "different generation");
        parent = yard_destination(argv[4], argv[2], &leaf);
        int vault = directory(AT_FDCWD, argv[2]);
        int root = directory(vault, id);
        readback = stored_manifest(root);
        store = directory(root, "store");
        runs = directory(root, "runs");
        close(root);
        close(vault);
    } else {
        store = directory(AT_FDCWD, argv[2]);
        runs = directory(AT_FDCWD, argv[3]);
        parent = yard_vault(argv[4], argv[2], argv[3], true);
        outside_private(parent);
        if (flock(parent, LOCK_SH) < 0 || exists(parent, POOL))
            errx(1, "use --incremental for an incremental vault");
        if (exists(parent, id)) {
            sync_dir(parent);
            puts("existing");
            return;
        }
    }
    int out = stage(parent, restore, token);
    members(prefix, store, runs, out, readback,
            restore ? NULL : create_file(out, "manifest", 0400));
    finish_stage(out);
    close(parent);
    close(store);
    close(runs);
    puts(token);
}

static void publish(char **argv, bool restore)
{
    const char *leaf = argv[3];
    char name[sizeof(RESTORE) + TOKEN];
    stage_name(name, restore ? argv[3] : argv[4], restore);
    int parent = restore ? yard_destination(argv[2], NULL, &leaf) : directory(AT_FDCWD, argv[2]);
    int dir = directory(parent, name);
    struct stat st;
    if (fstat(dir, &st) || st.st_uid != geteuid() || (st.st_mode & 077))
        errx(1, "expected private staging directory");
    if (restore) {
        FILE *receipt = create_file(dir, "restore.json", 0600);
        char buf[8192];
        size_t n;
        while ((n = fread(buf, 1, sizeof buf, stdin)))
            if (fwrite(buf, 1, n, receipt) != n)
                err(1, "write restore receipt");
        if (ferror(stdin))
            err(1, "read restore receipt");
        seal(receipt);
    } else {
        char prefix[HEADER], id[65];
        header(prefix, id);
        if (strcmp(leaf, id))
            errx(1, "different generation");
        validate(dir, prefix);
    }
    sync_dir(dir);
    close(dir);
    bool created = yard_publish(parent, name, leaf, restore);
    close(parent);
    puts(created ? "ok" : "existing");
}

bool yard_publish(int parent, const char *name, const char *leaf, bool restore)
{
    int rc = renameat2(parent, name, parent, leaf, RENAME_NOREPLACE);
    if (rc && (errno == ENOSYS || errno == EINVAL || errno == EOPNOTSUPP))
        err(1, "publication needs a filesystem supporting RENAME_NOREPLACE");
    if (rc && (restore || (errno != EEXIST && errno != ENOTEMPTY)))
        err(1, "publish generation");
    /* Another writer may have installed the same generation. Only
     * discard the private stage we just checked, never the winner. */
    if (rc)
        remove_private_tree(parent, name, true);
    sync_dir(parent);
    return !rc;
}

/* Assemble an entire selected vault beside a new destination. Slop
 * authorizes the final rename only after re-reading every staged index. */
static void vault_copy(char **argv)
{
    const char *leaf;
    int parent = yard_destination(argv[3], argv[2], &leaf);
    if (!strcmp(argv[1], "backup-vault-plan")) {
        puts("ok");
    } else if (!strcmp(argv[1], "backup-vault-stage")) {
        char nonce[33];
        int dir = yard_stage(parent, true, nonce);
        close(dir);
        sync_dir(parent);
        puts(nonce);
    } else {
        char name[sizeof(RESTORE) + TOKEN];
        stage_name(name, argv[4], true);
        int dir = directory(parent, name);
        struct stat st;
        if (fstat(dir, &st) || st.st_uid != geteuid() || (st.st_mode & 077) || !exists(dir, POOL))
            errx(1, "expected a private vault stage");
        sync_dir(dir);
        close(dir);
        yard_publish(parent, name, leaf, true);
        puts("ok");
    }
    close(parent);
}

int yard_backup(int argc, char **argv)
{
    umask(0077);
    if ((argc == 4 && (!strcmp(argv[1], "backup-vault-plan") || !strcmp(argv[1], "backup-vault-stage"))) ||
        (argc == 5 && !strcmp(argv[1], "backup-vault-publish")))
        vault_copy(argv);
    else if (!strcmp(argv[1], "backup-stage") || !strcmp(argv[1], "restore-stage") ||
        !strcmp(argv[1], "restore-pool"))
        prepare(argc, argv, argv[1][0] == 'r');
    else if (argc == 3 && !strcmp(argv[1], "backup-check")) {
        char prefix[HEADER], id[65];
        header(prefix, id);
        int dir = directory(AT_FDCWD, argv[2]);
        validate(dir, prefix);
        close(dir);
        puts("ok");
    } else if ((argc == 5 && !strcmp(argv[1], "backup-publish")) ||
               (argc == 4 && !strcmp(argv[1], "restore-publish")))
        publish(argv, argv[1][0] == 'r');
    else
        errx(1, "invalid transfer command");
    if (fflush(stdout) == EOF)
        err(1, "transfer status");
    return 0;
}
