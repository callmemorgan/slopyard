/* Shared Linux directory operations for writers and local runner state. */
#ifndef YARD_DIRS_H
#define YARD_DIRS_H
#include <dirent.h>
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <linux/openat2.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static inline int find_directory(int parent, const char *name)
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

static inline int directory(int parent, const char *name)
{
    int fd = find_directory(parent, name);
    if (fd < 0)
        err(1, "%s", name);
    return fd;
}

static inline int make_directory(int parent, const char *name)
{
    if (mkdirat(parent, name, 0700) < 0 && errno != EEXIST)
        err(1, "%s", name);
    int fd = directory(parent, name);
    if (fsync(parent) < 0)
        err(1, "sync parent of %s", name);
    return fd;
}

static inline bool contains_path(const char *parent, const char *child)
{
    size_t n = strlen(parent);
    return !strncmp(parent, child, n) && (n == 1 || !child[n] || child[n] == '/');
}

#define PRIVATE_VAULT ".yard-private-v1"

static inline void outside_private(int dir)
{
    struct stat here, parent, marker;
    int fd = dup(dir);
    if (fd < 0 || fstat(fd, &here))
        err(1, "inspect destination");
    for (;;) {
        if (!fstatat(fd, PRIVATE_VAULT, &marker, AT_SYMLINK_NOFOLLOW) || errno != ENOENT)
            errx(1, "choose a location outside the private vault");
        int up = openat(fd, "..", O_PATH | O_DIRECTORY | O_NOFOLLOW);
        close(fd);
        if (up < 0 || fstat(up, &parent))
            err(1, "inspect destination parent");
        if (parent.st_dev == here.st_dev && parent.st_ino == here.st_ino) {
            close(up);
            return;
        }
        here = parent;
        fd = up;
    }
}

static inline void check_location(const char *root, const char *path, bool parent_only)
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

/* Create only the last component. A new directory inside the other
 * tree must be rejected before modifying either tree. */
static inline int separate_directory(const char *path, const char *other, bool create)
{
    int fd = find_directory(AT_FDCWD, path);
    if (fd < 0) {
        if (!create)
            err(1, "%s", path);
        char *parent_path = strdup(path), *leaf_path = strdup(path);
        if (!parent_path || !leaf_path)
            err(1, "strdup");
        const char *parent = dirname(parent_path);
        int parent_fd = directory(AT_FDCWD, parent);
        check_location(other, parent, true);
        outside_private(parent_fd);
        fd = make_directory(parent_fd, basename(leaf_path));
        close(parent_fd);
        free(parent_path);
        free(leaf_path);
    }
    check_location(other, path, false);
    outside_private(fd);
    return fd;
}

static inline void sync_dir(int fd)
{
    if (fsync(fd) < 0)
        err(1, "sync directory");
}

static inline bool dot(const char *name)
{
    return !strcmp(name, ".") || !strcmp(name, "..");
}

static inline struct dirent *next_entry(DIR *dir)
{
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry && errno)
            err(1, "read directory");
        if (!entry || !dot(entry->d_name))
            return entry;
    }
}

/* Used only for disposable runner trees and unpublished duplicate stages.
 * Never cross mounts (including bind mounts) or follow links. */
static inline void remove_private_tree(int parent, const char *name, bool root)
{
    struct stat st;
    if (fstatat(parent, name, &st, AT_SYMLINK_NOFOLLOW) < 0) {
        if (errno == ENOENT)
            return;
        err(1, "inspect %s", name);
    }
    if (!S_ISDIR(st.st_mode)) {
        if (root)
            errx(1, "refusing to clean a non-directory tree");
        if (unlinkat(parent, name, 0) < 0)
            err(1, "remove %s", name);
        return;
    }
    struct open_how how = {
        .flags = O_RDONLY | O_DIRECTORY | O_CLOEXEC,
        .resolve = RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV,
    };
    int fd = syscall(SYS_openat2, parent, name, &how, sizeof how);
    if (fd < 0)
        err(1, "open %s for cleanup", name);
    if ((st.st_mode & 0700) != 0700 && fchmod(fd, 0700) < 0)
        err(1, "make %s writable", name);
    DIR *entries = fdopendir(fd);
    if (!entries)
        err(1, "read %s", name);
    struct dirent *entry;
    while ((entry = next_entry(entries)))
        remove_private_tree(fd, entry->d_name, false);
    closedir(entries);
    if (unlinkat(parent, name, AT_REMOVEDIR) < 0)
        err(1, "remove %s", name);
}

#endif
