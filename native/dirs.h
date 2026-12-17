/* Shared Linux directory operations for writers and local runner state. */
#ifndef YARD_DIRS_H
#define YARD_DIRS_H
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
        fd = make_directory(parent_fd, basename(leaf_path));
        close(parent_fd);
        free(parent_path);
        free(leaf_path);
    }
    check_location(other, path, false);
    return fd;
}
#endif
