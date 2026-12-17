#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <limits.h>
#include <linux/openat2.h>
#include <openssl/evp.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

int yard_validate(int blobs, int fd, const char *id);

static int find_directory(int parent, const char *name)
{
    struct open_how how = {
        .flags = O_RDONLY | O_DIRECTORY,
        .resolve = RESOLVE_NO_SYMLINKS,
    };
    int fd = syscall(SYS_openat2, parent, name, &how, sizeof(how));
    if (fd < 0 && errno != ENOENT)
        err(1, "%s", name);
    return fd;
}

static int directory(int parent, const char *name)
{
    int fd = find_directory(parent, name);
    if (fd < 0)
        err(1, "%s", name);
    return fd;
}

static int make_directory(int parent, const char *name)
{
    if (mkdirat(parent, name, 0700) < 0 && errno != EEXIST)
        err(1, "%s", name);
    int fd = directory(parent, name);
    if (fsync(parent) < 0)
        err(1, "sync parent of %s", name);
    return fd;
}

static bool contains_path(const char *parent, const char *child)
{
    size_t n = strlen(parent);
    return !strncmp(parent, child, n) && (n == 1 || !child[n] || child[n] == '/');
}

static void check_location(const char *root, const char *path, bool parent_only)
{
    char *source = realpath(root, NULL);
    if (!source)
        err(1, "%s", root);
    char *dest = realpath(path, NULL);
    if (!dest)
        err(1, "%s", path);
    if (contains_path(source, dest) || (!parent_only && contains_path(dest, source)))
        errx(1, "store and source trees must be separate");
    free(dest);
    free(source);
}

static void init(char *store, const char *root)
{
    int fd = find_directory(AT_FDCWD, store);
    if (fd < 0) {
        /* Only the last component may be new. Check before creating it. */
        char *copy = strdup(store);
        if (!copy)
            err(1, "strdup");
        const char *parent = dirname(copy);
        int parent_fd = directory(AT_FDCWD, parent);
        check_location(root, parent, true);
        fd = make_directory(parent_fd, basename(store));
        close(parent_fd);
        free(copy);
    }

    check_location(root, store, false);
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

static void install(int dir, int in, const char *target, const struct stat *file,
                    int dependencies, char id[65])
{
    /* The inode stays unnamed until complete, even if the process is killed. */
    int tmp = openat(dir, ".", O_TMPFILE | O_RDWR, 0600);
    if (tmp < 0)
        err(1, "create object");
    digest(in, target, tmp, id);
    if (file)
        check_unchanged(in, file);
    if (dependencies >= 0) {
        int status = yard_validate(dependencies, tmp, id);
        if (status)
            errx(status, "%s", status == 3 ? "missing blob" : "invalid manifest or blob");
    }
    if (fchmod(tmp, 0400) < 0 || fsync(tmp) < 0)
        err(1, "finish object");
    if (publish(tmp, dir, id) < 0) {
        if (errno != EEXIST)
            err(1, "install %s", id);
        struct stat st;
        int existing = regular(dir, id, &st);
        char actual[65];
        digest(existing, NULL, -1, actual);
        check_unchanged(existing, &st);
        close(existing);
        if (strcmp(actual, id))
            errx(1, "corrupt object %s", id);
    }
    close(tmp);
    if (fsync(dir) < 0)
        err(1, "sync object directory");
}

static void put(int blobs, int parent, char *path)
{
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
    if (S_ISDIR(st.st_mode)) {
        puts("d -");
    } else if (S_ISREG(st.st_mode)) {
        int in = regular(parent, name, &st);
        install(blobs, in, NULL, &st, -1, id);
        close(in);
        printf("%c %s\n", st.st_mode & 0111 ? 'x' : 'f', id);
    } else if (S_ISLNK(st.st_mode)) {
        char target[PATH_MAX + 1];
        ssize_t n = readlinkat(parent, name, target, sizeof(target));
        if (n < 0)
            err(1, "%s", name);
        if (!n || n == sizeof(target) || target[0] == '/' || memchr(target, 0, n))
            errx(1, "invalid link target: %s", name);
        target[n] = '\0';
        for (const char *p = target; *p; ) {
            size_t len = strcspn(p, "/");
            if (len == 2 && !memcmp(p, "..", 2))
                errx(1, "unsafe link target: %s", name);
            p += len;
            if (*p)
                p++;
        }
        install(blobs, -1, target, NULL, -1, id);
        printf("l %s\n", id);
    } else {
        errx(1, "unsupported file type: %s", name);
    }
    close(parent);
}

int main(int argc, char **argv)
{
    bool initializing = argc == 4 && !strcmp(argv[1], "init");
    bool putting = argc == 5 && !strcmp(argv[1], "put");
    bool sealing = argc == 3 && !strcmp(argv[1], "seal");
    bool storing = argc == 3 && !strcmp(argv[1], "blob");
    bool opening = argc == 3 && !strcmp(argv[1], "open");
    bool hashing = argc == 2 && !strcmp(argv[1], "hash");
    if (!initializing && !putting && !sealing && !storing && !opening && !hashing)
        errx(1, "usage: yard-io init STORE ROOT | put STORE ROOT RELPATH | "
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
                    sealing ? blobs : -1, id);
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
            put(blobs, root, argv[4]);
            close(blobs);
            close(store);
        }
    }
    if (fflush(stdout) == EOF || ferror(stdout))
        err(1, "stdout");
    return 0;
}
