#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64

#include <errno.h>
#include <fcntl.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char hex[] = "0123456789abcdef";
/* One operation per process. Preserve a missing-object result across
 * cleanup so callers do not have to parse an errno string. */
static int failure = 1;

static void missing_if_absent(void)
{
    if (errno == ENOENT)
        failure = 3;
}

struct entry {
    char kind;
    char *id;
    char *path;
};

/* Optional index for extraction only. The parent always precedes its
 * children, but siblings such as "a-" can sort between "a" and "a/b". */
struct selection {
    size_t parent;
    bool include, tree;
};

static bool valid_id(const char *id)
{
    return strlen(id) == 64 && strspn(id, hex) == 64;
}

static void encode(char *out, const unsigned char *bytes, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        *out++ = hex[bytes[i] >> 4];
        *out++ = hex[bytes[i] & 15];
    }
    *out = 0;
}

#ifndef YARD_WRITER
static const int dir_flags = O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;

/* If leaf is requested, stop at the parent. Never follow even intermediate links. */
static int walk(int root, char *path, char **leaf)
{
    int fd = openat(root, *path == '/' ? "/" : ".", O_PATH | dir_flags);
    while (fd >= 0) {
        path += strspn(path, "/");
        char *end = strchr(path, '/');
        if (!end && leaf) {
            *leaf = path;
            break;
        }
        if (!*path)
            break;
        if (end)
            *end = 0;
        int next = openat(fd, path, O_PATH | dir_flags);
        close(fd);
        fd = next;
        if (!end)
            break;
        *end = '/';
        path = end + 1;
    }
    return fd;
}

static bool same_dir(const struct stat *a, const struct stat *b)
{
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

/* Check actual ancestors, including when the caller used relative paths or "..". */
static bool outside_store(int store, int parent)
{
    struct stat boundary, here;
    if (fstat(store, &boundary) < 0 || fstat(parent, &here) < 0)
        return false;
    int fd = dup(parent);
    bool outside = false;
    while (fd >= 0 && !same_dir(&here, &boundary)) {
        struct stat marker;
        if (!fstatat(fd, ".yard-private-v1", &marker, AT_SYMLINK_NOFOLLOW) || errno != ENOENT)
            break;
        int up = openat(fd, "..", O_PATH | dir_flags);
        close(fd);
        fd = up;
        struct stat child = here;
        if (fd < 0 || fstat(fd, &here) < 0)
            break;
        if (same_dir(&child, &here)) {
            outside = true;
            break;
        }
    }
    if (fd >= 0)
        close(fd);
    return outside;
}

#endif

/* Hash the same bytes we consume. Only manifests and link targets need buffering. */
static bool consume(int fd, const char *id, int output, char **text)
{
    struct stat st;
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    unsigned char buf[65536], digest[EVP_MAX_MD_SIZE];
    char actual[65], *data = NULL;
    size_t used = 0;
    bool ok = false;
    if (fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || !ctx ||
        EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) != 1)
        goto done;
    if (text) {
        if ((uintmax_t)st.st_size >= SIZE_MAX)
            goto done;
        data = malloc((size_t)st.st_size + 1);
        if (!data)
            goto done;
    }
    for (;;) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0)
            goto done;
        if (!n)
            break;
        if (EVP_DigestUpdate(ctx, buf, (size_t)n) != 1)
            goto done;
        if (text) {
            if ((size_t)n > (size_t)st.st_size - used || memchr(buf, 0, (size_t)n))
                goto done;
            memcpy(data + used, buf, (size_t)n);
            used += (size_t)n;
        }
        if (output >= 0) {
            for (ssize_t pos = 0; pos < n;) {
                ssize_t written = write(output, buf + pos, (size_t)(n - pos));
                if (written <= 0)
                    goto done;
                pos += written;
            }
        }
    }
    if (EVP_DigestFinal_ex(ctx, digest, NULL) != 1)
        goto done;
    encode(actual, digest, 32);
    if (strcmp(actual, id))
        goto done;
    if (text) {
        if (used != (size_t)st.st_size)
            goto done;
        data[used] = 0;
        *text = data;
        data = NULL;
    }
    ok = true;
done:
    free(data);
    EVP_MD_CTX_free(ctx);
    return ok;
}

static bool object(int dir, const char *id, int output, char **text)
{
    int fd = openat(dir, id, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
    if (fd < 0) {
        missing_if_absent();
        return false;
    }
    bool ok = consume(fd, id, output, text);
    close(fd);
    return ok;
}

static bool safe_path(const char *path)
{
    if (!*path || *path == '/')
        return false;
    for (;;) {
        size_t n = strcspn(path, "/");
        if (n == 2 && !memcmp(path, "..", 2))
            return false;
        if (!n || (n == 1 && *path == '.'))
            return false;
        if (!path[n])
            return true;
        path += n + 1;
    }
}

/* Classify a link target for an entry with depth slashes in its name:
 * 'l' stays inside its own directory, 'p' first climbs through literal
 * leading ".." components and never above the snapshot root. Zero is
 * unsafe. Entry parents are real directories, so depth is physical. */
static char link_kind(const char *target, size_t depth)
{
    size_t ups = 0;
    if (!*target || *target == '/')
        return 0;
    while (target[0] == '.' && target[1] == '.' && (!target[2] || target[2] == '/')) {
        ups++;
        target += target[2] ? 3 : 2;
    }
    /* The remainder may be empty: the directory reached by climbing. */
    for (const char *p = target;;) {
        size_t n = strcspn(p, "/");
        if (n == 2 && !memcmp(p, "..", 2))
            return 0;
        if (!p[n])
            break;
        p += n + 1;
    }
    if (ups > depth)
        return 0;
    return ups ? 'p' : 'l';
}

static size_t depth_of(const char *path)
{
    size_t n = 0;
    for (; *path; path++)
        n += *path == '/';
    return n;
}

static bool decode_path(char *path)
{
    char *out = path;
    for (const char *p = path; *p; p += 2) {
        const char *hi = strchr(hex, p[0]);
        const char *lo = strchr(hex, p[1]);
        if (!hi || !lo || !p[1] || (hi == hex && lo == hex))
            return false;
        *out++ = (char)((hi - hex) * 16 + (lo - hex));
    }
    *out = 0;
    return safe_path(path);
}

static int compare_path(const void *path, const void *item)
{
    const struct entry *e = item;
    return strcmp(path, e->path);
}

/* Keep pointers into the verified manifest. Earlier entries form a sorted index. */
static bool parse(char *data, struct entry **entries, size_t *count, struct selection **plan)
{
    /* The v2 header marks exactly those manifests with a parent link, so
     * every older tree keeps its v1 bytes and ID. */
    static const char header[] = "yard-snapshot-v1\n", parents[] = "yard-snapshot-v2\n";
    bool v2 = !strncmp(data, parents, sizeof parents - 1);
    if (!v2 && strncmp(data, header, sizeof header - 1))
        return false;
    char *line = data + sizeof header - 1;
    size_t n = 0, climbing = 0;
    for (char *p = line; *p; p++)
        n += *p == '\n';
    struct entry *items = calloc(n, sizeof *items);
    if (n && !items)
        return false;
    *entries = items;
    *count = n;
    if (plan) {
        *plan = calloc(n, sizeof **plan);
        if (n && !*plan)
            return false;
    }
    for (size_t i = 0; i < n; i++) {
        struct entry *e = &items[i];
        char *end = strchr(line, '\n');
        *end = 0;
        if (!*line || !strchr(v2 ? "dfxlp" : "dfxl", *line) || line[1] != ' ')
            return false;
        e->kind = line[0];
        climbing += e->kind == 'p';
        e->id = line + 2;
        char *space = strchr(e->id, ' ');
        if (!space)
            return false;
        *space = 0;
        if (e->kind == 'd' ? strcmp(e->id, "-") != 0 : !valid_id(e->id))
            return false;
        e->path = space + 1;
        if (!decode_path(e->path) || (i && strcmp(items[i - 1].path, e->path) >= 0))
            return false;
        size_t parent_index = n;
        char *slash = strrchr(e->path, '/');
        if (slash) {
            *slash = 0;
            const struct entry *parent = bsearch(e->path, items, i, sizeof *items, compare_path);
            *slash = '/';
            if (!parent || parent->kind != 'd')
                return false;
            parent_index = (size_t)(parent - items);
        }
        if (plan)
            (*plan)[i].parent = parent_index;
        line = end + 1;
    }
    return !*line && v2 == (climbing > 0);
}

/* A negative parent means verify only. */
static bool apply(int blobs, const struct entry *e, int parent, const char *name)
{
    if (e->kind == 'd') {
        if (parent < 0)
            return true;
        if (mkdirat(parent, name, 0755) < 0)
            return false;
        if (fchmodat(parent, name, 0755, AT_SYMLINK_NOFOLLOW) == 0)
            return true;
        unlinkat(parent, name, AT_REMOVEDIR);
        return false;
    }
    if (e->kind == 'l' || e->kind == 'p') {
        char *target = NULL;
        bool ok = object(blobs, e->id, -1, &target) &&
                  link_kind(target, depth_of(e->path)) == e->kind &&
                  (parent < 0 || symlinkat(target, parent, name) == 0);
        free(target);
        return ok;
    }
    if (parent < 0)
        return object(blobs, e->id, -1, NULL);

    int fd = openat(parent, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return false;
    bool ok = object(blobs, e->id, fd, NULL) && fchmod(fd, e->kind == 'x' ? 0755 : 0644) == 0;
    if (close(fd) < 0)
        ok = false;
    if (!ok)
        unlinkat(parent, name, 0);
    return ok;
}

#ifdef YARD_WRITER
/* The writer checks its still-private inode with the same decoder as
 * recovery. The standalone reader remains a single C source file. */
char yard_link_kind(const char *target, size_t depth)
{
    return link_kind(target, depth);
}

static int validate_file(int blobs, int fd, const char *id, bool contents)
{
    char *data = NULL;
    struct entry *entries = NULL;
    size_t count = 0;
    bool ok = lseek(fd, 0, SEEK_SET) == 0 && consume(fd, id, -1, &data) &&
              parse(data, &entries, &count, NULL);
    for (size_t i = 0; contents && ok && i < count; i++)
        ok = apply(blobs, &entries[i], -1, NULL);
    free(entries);
    free(data);
    return ok ? 0 : failure;
}

int yard_validate(int blobs, int fd, const char *id)
{
    return validate_file(blobs, fd, id, true);
}

/* A preview has no installed blobs. Existing links were verified on
 * the base, and the workspace reader validated each proposed link. */
int yard_preview(int fd, const char *id)
{
    return validate_file(-1, fd, id, false);
}

/* A stopped-store scan verifies the union of referenced file contents
 * separately. Link validity depends on each individual path's depth,
 * even when several entries refer to the very same payload. */
int yard_layout(int blobs, int snapshots, const char *id)
{
    char *data = NULL;
    struct entry *entries = NULL;
    size_t count = 0;
    bool ok = valid_id(id) && object(snapshots, id, -1, &data) && parse(data, &entries, &count, NULL);
    for (size_t i = 0; ok && i < count; i++)
        if (entries[i].kind == 'l' || entries[i].kind == 'p')
            ok = apply(blobs, &entries[i], -1, NULL);
    free(entries);
    free(data);
    return ok ? 0 : failure;
}
#else
/* Filter only after authenticating and parsing the entire manifest.
 * The normal staging, link checks and no-replace publication still apply
 * to the result. This makes no integrity claim for unselected payloads. */
static bool select_entries(struct entry *entries, struct selection *plan, size_t *count,
                           int argc, char **argv)
{
    size_t n = *count;
    if (!n || !argc || argc % 2)
        return false;
    for (int i = 0; i < argc; i += 2) {
        bool tree = !strcmp(argv[i], "--tree");
        if (!tree && strcmp(argv[i], "--entry"))
            return false;
        const struct entry *e = bsearch(argv[i+1], entries, n, sizeof *entries, compare_path);
        if (!e || (tree && e->kind != 'd'))
            return false;
        struct selection *s = &plan[e - entries];
        s->include = true;
        if (tree)
            s->tree = true;
    }
    /* Propagate subtree requests down, then required directories up.
     * An implicit parent must never pull in an unrequested sibling. */
    for (size_t i = 0; i < n; ++i) {
        size_t parent = plan[i].parent;
        if (parent != n && plan[parent].tree)
            plan[i].tree = plan[i].include = true;
    }
    for (size_t i = n; i-- > 0;)
        if (plan[i].include && plan[i].parent != n)
            plan[plan[i].parent].include = true;
    size_t used = 0;
    for (size_t i = 0; i < n; ++i)
        if (plan[i].include)
            entries[used++] = entries[i];
    *count = used;
    return true;
}

static bool recover(int store, int blobs, struct entry *entries, size_t count, char *dest)
{
    int parent = -1, staging = -1, root = -1;
    char *name = NULL;
    char stage[sizeof ".yard-recover-" + 32] = ".yard-recover-";
    const char *error = "unsafe or unavailable destination";
    size_t done = 0;
    bool ok = false;
    if (dest) {
        size_t len = strlen(dest);
        while (len && dest[len - 1] == '/')
            dest[--len] = 0;
        parent = walk(AT_FDCWD, dest, &name);
        struct stat st;
        unsigned char random[16];
        if (parent < 0 || !*name || !outside_store(store, parent) ||
            fstatat(parent, name, &st, AT_SYMLINK_NOFOLLOW) == 0 || errno != ENOENT ||
            RAND_bytes(random, sizeof random) != 1)
            goto out;
        encode(stage + strlen(stage), random, sizeof random);
        error = "cannot prepare staging directory";
        signal(SIGXFSZ, SIG_IGN); /* Treat file size limits as ordinary write errors. */
        umask(0);
        if (!strcmp(stage, name) || mkdirat(parent, stage, 0700) < 0)
            goto out;
        staging = openat(parent, stage, O_PATH | dir_flags);
        if (staging < 0) {
            unlinkat(parent, stage, AT_REMOVEDIR);
            goto out;
        }
        /* The wrapper stays private even after the tree gets its final mode. */
        if (mkdirat(staging, "tree", 0700) < 0)
            goto out;
        root = openat(staging, "tree", O_RDONLY | dir_flags);
        if (root < 0)
            goto out;
    }
    error = dest ? "invalid blob or failed to restore entry" : "invalid blob";
    for (; done < count; done++) {
        char *leaf = NULL;
        int dir = -1;
        if (dest && (dir = walk(root, entries[done].path, &leaf)) < 0)
            goto out;
        bool valid = apply(blobs, &entries[done], dir, leaf);
        if (dir >= 0)
            close(dir);
        if (!valid)
            goto out;
    }
    error = "cannot publish destination";
    ok = !dest || (fchmod(root, 0755) == 0 && outside_store(store, parent) &&
                   renameat2(staging, "tree", parent, name, RENAME_NOREPLACE) == 0);
out:
    if (!ok && root >= 0) {
        /* Reverse manifest order removes children before their parents. */
        while (done) {
            struct entry *e = &entries[--done];
            char *leaf;
            int dir = walk(root, e->path, &leaf);
            if (dir >= 0) {
                unlinkat(dir, leaf, e->kind == 'd' ? AT_REMOVEDIR : 0);
                close(dir);
            }
        }
    }
    if (root >= 0)
        close(root);
    if (staging >= 0) {
        if (!ok)
            unlinkat(staging, "tree", AT_REMOVEDIR);
        close(staging);
        if (unlinkat(parent, stage, AT_REMOVEDIR) < 0)
            perror("yard-recover: removing staging directory");
    }
    if (parent >= 0)
        close(parent);
    if (!ok && !dest && done < count)
        fprintf(stderr, "yard-recover: %s %s\n", failure == 3 ? "missing blob" : error,
                entries[done].id);
    else if (!ok)
        fprintf(stderr, "yard-recover: %s\n", failure == 3 ? "missing blob" : error);
    return ok;
}

int main(int argc, char **argv)
{
    bool restore = argc == 5 && !strcmp(argv[1], "restore");
    bool extract = argc >= 7 && !strcmp(argv[1], "extract");
    bool blob = argc == 4 && !strcmp(argv[1], "verify-blob");
    if (!restore && !extract && !blob && !(argc == 4 && !strcmp(argv[1], "verify"))) {
        fputs("usage: yard-recover verify STORE ID | verify-blob STORE ID | restore STORE ID DEST\n"
              "       yard-recover extract STORE ID DEST (--entry PATH | --tree DIR)...\n", stderr);
        return 2;
    }
    const char *id = argv[3];
    if (!*argv[2] || !valid_id(id)) {
        fputs("yard-recover: invalid store path or snapshot ID\n", stderr);
        return 1;
    }
    int store = walk(AT_FDCWD, argv[2], NULL);
    if (store < 0) {
        missing_if_absent();
        perror("yard-recover: opening store");
        return failure;
    }
    int blobs = openat(store, "blobs", O_PATH | dir_flags);
    if (blobs < 0)
        missing_if_absent();
    int snapshots = blob ? -1 : openat(store, "snapshots", O_PATH | dir_flags);
    if (!blob && snapshots < 0)
        missing_if_absent();
    char *data = NULL;
    struct entry *entries = NULL;
    size_t count = 0;
    struct selection *plan = NULL;
    bool ok = blobs >= 0 && (blob ? object(blobs, id, -1, NULL) :
              snapshots >= 0 && object(snapshots, id, -1, &data) &&
              parse(data, &entries, &count, extract ? &plan : NULL));
    size_t total = count;
    if (snapshots >= 0)
        close(snapshots);
    if (!ok) {
        fprintf(stderr, "yard-recover: %s %s\n", failure == 3 ? "missing" : "invalid",
                blob ? "store or blob" : "store or manifest");
    } else if (extract && !select_entries(entries, plan, &count, argc - 5, argv + 5)) {
        fputs("yard-recover: expected --entry PATH or --tree DIR present in the snapshot\n", stderr);
        ok = false;
    } else if (!blob) {
        ok = recover(store, blobs, entries, count, restore || extract ? argv[4] : NULL);
    }
    if (blobs >= 0)
        close(blobs);
    close(store);
    free(entries);
    free(plan);
    free(data);
    if (ok && extract) {
        if (printf("{\"type\":\"extract.v1\",\"snapshot\":\"%s\",\"entries\":%zu,"
                   "\"manifest_entries\":%zu}\n", id, count, total) < 0 || fflush(stdout) == EOF) {
            perror("yard-recover: writing extraction receipt");
            return 1;
        }
    } else if (ok && (puts(id) == EOF || fflush(stdout) == EOF)) {
        perror("yard-recover: writing snapshot ID");
        return 1;
    }
    return ok ? 0 : failure;
}
#endif
