/* Incremental vault I/O. Slop supplies the verified, scoped object set.
 * Each object is durable before the small index naming it can be published.
 * Readers of a generation need no parent generation or mutable pointer. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "dirs.h"
#include "backup.h"
#include <inttypes.h>
#include <stdio.h>
#include <sys/file.h>

#define STAGE ".yard-backup-"
#define MAGIC "yard-transfer-v1\n"
#define HEADER (sizeof(MAGIC) - 1 + 130)
#define HEX "0123456789abcdef"

enum area { RECORD, BLOB, CHECK_BLOB, DECISION, CHECK_SNAPSHOT, SNAPSHOT, AREAS };
static const char tags[] = "abcdks";
static const char *const paths[AREAS] = {
    "records/blobs", "store/blobs", "checkpoints/blobs",
    "decisions/blobs", "checkpoints/snapshots", "store/snapshots"
};
static const char *const stores[] = { "records", "store", "checkpoints", "decisions", NULL };

struct storage {
    int dir[AREAS];
    bool runner;
};

struct entry {
    enum area area;
    const char *key, *id;
    uintmax_t size;
};

struct count {
    uintmax_t objects, bytes;
};

static bool hex(const char *s, size_t length)
{
    return strlen(s) == length && strspn(s, HEX) == length;
}

static bool exists(int dir, const char *name)
{
    struct stat st;
    if (dir < 0)
        return false;
    if (!fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW))
        return true;
    if (errno == ENOENT)
        return false;
    err(1, "inspect %s", name);
}

static bool stage_name(const char *s)
{
    return !strncmp(s, STAGE, sizeof(STAGE)-1) && hex(s + sizeof(STAGE)-1, 32);
}

/* A fresh vault has one format. Interrupted initialization can leave some
 * of the pool directories in place. Writers complete them on retry. */
static void initialize(int vault, const char *id, bool plan)
{
    if (vault < 0)
        return;
    if (flock(vault, plan ? LOCK_SH : LOCK_EX) < 0)
        err(1, "lock incremental vault");
    if (!exists(vault, POOL)) {
        DIR *check = fdopendir(directory(vault, "."));
        if (!check || next_entry(check))
            errx(1, "expected an empty or incremental vault, use transfer to a new vault");
        closedir(check);
    }
    if (plan || exists(vault, id))
        return;
    int pool = make_directory(vault, POOL);
    for (int i = 0; stores[i]; i++) {
        int dir = make_directory(pool, stores[i]);
        close(make_directory(dir, "blobs"));
        close(make_directory(dir, "snapshots"));
        close(dir);
    }
    close(pool);
}

static struct storage pooled(int vault, bool allow_missing)
{
    struct storage s = {0};
    int pool = vault < 0 ? -1 : find_directory(vault, POOL);
    for (int i = 0; i < AREAS; ++i) {
        s.dir[i] = pool < 0 ? -1 : find_directory(pool, paths[i]);
        if (s.dir[i] < 0 && !allow_missing)
            errx(1, "missing pool directory %s", paths[i]);
    }
    if (!allow_missing) {
        close(directory(pool, "records/snapshots"));
        close(directory(pool, "decisions/snapshots"));
    }
    if (pool >= 0)
        close(pool);
    return s;
}

/* The same sender describes a stopped runner or a full archive. */
static struct storage direct(int store, int runs)
{
    struct storage s = {.runner = true};
    s.dir[RECORD] = runs;
    s.dir[BLOB] = directory(store, "blobs");
    s.dir[SNAPSHOT] = directory(store, "snapshots");
    s.dir[DECISION] = directory(runs, ".adoptions/blobs");
    s.dir[CHECK_BLOB] = find_directory(runs, ".checkpoints/blobs");
    s.dir[CHECK_SNAPSHOT] = find_directory(runs, ".checkpoints/snapshots");
    close(store);
    return s;
}

static struct storage sender(const char *source, const char *id)
{
    int vault = directory(AT_FDCWD, source);
    int gen = directory(vault, id);
    struct storage s;
    if (exists(gen, "index"))
        s = pooled(vault, false);
    else
        s = direct(directory(gen, "store"), directory(gen, "runs"));
    close(gen);
    close(vault);
    return s;
}

static void finish(struct storage *s, bool sync)
{
    for (int i = 0; i < AREAS; ++i) {
        if (s->dir[i] < 0)
            continue;
        if (sync)
            sync_dir(s->dir[i]);
        close(s->dir[i]);
    }
}

static FILE *index_file(int gen)
{
    DIR *listing = fdopendir(directory(gen, "."));
    if (!listing)
        err(1, "list generation");
    struct dirent *e = next_entry(listing);
    if (!e || strcmp(e->d_name, "index") || next_entry(listing))
        errx(1, "expected a single incremental index");
    closedir(listing);
    int fd = openat(gen, "index", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1)
        errx(1, "invalid incremental index");
    FILE *f = fdopen(fd, "r");
    if (!f)
        err(1, "open generation index");
    return f;
}

static void match(FILE *f, const char *expected, size_t size)
{
    char line[512];
    if (size > sizeof line || fread(line, 1, size, f) != size || memcmp(expected, line, size))
        errx(1, "changed incremental index");
}

static void header(char *raw, char *id, char *head)
{
    size_t offset = sizeof(MAGIC)-1;
    if (fread(raw, 1, HEADER, stdin) != HEADER || memcmp(raw, MAGIC, offset) ||
        raw[offset+64] != '\n' || raw[HEADER-1] != '\n')
        errx(1, "invalid transfer header");
    memcpy(id, raw + offset, 64);
    memcpy(head, raw + offset + 65, 64);
    id[64] = head[64] = 0;
    if (!hex(id, 64) || !hex(head, 64))
        errx(1, "invalid transfer roots");
}

static struct entry parse(char *line)
{
    const char *tag = strchr(tags, *line);
    if (!*line || !tag || line[1] != ' ')
        errx(1, "unknown transfer area");
    struct entry e = {.area = tag-tags};
    line += 2;
    if (e.area == RECORD) {
        const char *alnum = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
        e.key = strsep(&line, " ");
        if (!line || !*e.key || !strchr(alnum, *e.key) || strlen(e.key) > 128)
            errx(1, "invalid attempt key");
        for (const char *p = e.key; *p; p++)
            if (!strchr(alnum, *p) && !strchr("._-", *p))
                errx(1, "invalid attempt key");
    }
    e.id = strsep(&line, " ");
    if (!line || !hex(e.id, 64) || !*line || line[strspn(line, "0123456789")] ||
        (line[0] == '0' && line[1]))
        errx(1, "invalid transfer item");
    errno = 0;
    e.size = strtoumax(line, NULL, 10);
    if (errno || (e.area == RECORD && e.size > 65536))
        errx(1, "invalid transfer size");
    return e;
}

static void add(struct count *n, uintmax_t bytes)
{
    if (n->bytes > UINTMAX_MAX - bytes || n->objects == UINTMAX_MAX)
        errx(1, "transfer too large");
    n->bytes += bytes;
    n->objects++;
}

/* Count raw file lengths even for unreferenced transfer progress. Only
 * generations are verified as graphs. Never label loose bytes recoverable. */
static void totals(int vault)
{
    int root = directory(vault, POOL);
    struct storage pool = pooled(vault, false);
    struct count total = {0};
    for (int area = 0; area < AREAS; ++area) {
        DIR *list = fdopendir(pool.dir[area]);
        if (!list)
            err(1, "list object pool");
        struct dirent *e;
        while ((e = next_entry(list))) {
            struct stat st;
            if (!hex(e->d_name, 64) || fstatat(dirfd(list), e->d_name, &st, AT_SYMLINK_NOFOLLOW)
                || !S_ISREG(st.st_mode) || st.st_nlink != 1)
                errx(1, "invalid object in %s", paths[area]);
            add(&total, st.st_size);
        }
        closedir(list);
    }
    for (int i = 0; stores[i]; ++i) {
        DIR *dir = fdopendir(directory(root, stores[i]));
        if (!dir)
            err(1, "list object area");
        struct dirent *e;
        while ((e = next_entry(dir)))
            if (strcmp(e->d_name, "blobs") && strcmp(e->d_name, "snapshots"))
                errx(1, "unexpected entry in object area");
        if (!strcmp(stores[i], "records") || !strcmp(stores[i], "decisions")) {
            DIR *empty = fdopendir(directory(dirfd(dir), "snapshots"));
            if (!empty || next_entry(empty))
                errx(1, "unexpected snapshot in record store");
            closedir(empty);
        }
        closedir(dir);
    }
    DIR *dir = fdopendir(root);
    if (!dir)
        err(1, "list object areas");
    struct dirent *e;
    while ((e = next_entry(dir))) {
        int i = 0;
        while (stores[i] && strcmp(stores[i], e->d_name))
            ++i;
        if (!stores[i])
            errx(1, "unknown object area");
    }
    closedir(dir);
    printf("%ju %ju\n", total.objects, total.bytes);
}

static bool receive(const struct entry *e, struct storage *source, struct storage *dest,
                    bool plan, bool existing, struct yard_writes *writes)
{
    int dir = source->dir[e->area];
    if (dir < 0)
        errx(1, "missing transfer source");
    bool state = source->runner && e->area == RECORD;
    if (state)
        dir = directory(dir, e->key);
    bool reused = yard_receive(dir, state ? "state" : e->id, dest->dir[e->area],
                                e->id, e->size, plan, existing, e->area == RECORD ? NULL : writes);
    if (state)
        close(dir);
    return reused;
}

static FILE *new_file(int dir, const char *name, mode_t mode)
{
    int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, mode);
    if (fd < 0)
        err(1, "create %s", name);
    FILE *f = fdopen(fd, "w");
    if (!f)
        err(1, "open %s", name);
    return f;
}

static void seal(FILE *f)
{
    if (fflush(f) || fsync(fileno(f)) || fclose(f))
        err(1, "sync transfer file");
}

/* Put each missing object under its digest before it can count as
 * progress. A failed transfer leaves no visible partial generation. */
static void transfer(char **argv, bool send, bool plan)
{
    char raw[HEADER], id[65], head[65], token[33];
    header(raw, id, head);
    if (send && strcmp(id, argv[3]))
        errx(1, "different transfer generation");
    struct storage source = send ? sender(argv[2], id) :
        direct(directory(AT_FDCWD, argv[2]), directory(AT_FDCWD, argv[3]));
    int vault = yard_vault(argv[4], argv[2], send ? argv[2] : argv[3], !plan);
    initialize(vault, id, plan);
    bool existing = exists(vault, id);
    struct storage dest = pooled(vault, !existing && plan);
    struct count missing = {0}, reused = {0};
    int stage = -1;
    FILE *out = NULL;
    if (!plan && !existing) {
        stage = yard_stage(vault, false, token);
        out = new_file(stage, "index", 0400);
        if (fwrite(raw, 1, HEADER, out) != HEADER)
            err(1, "write transfer header");
    }
    struct yard_writes *writes = out ? yard_begin_writes() : NULL;
    char line[512];
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line);
        if (!n || line[n-1] != '\n')
            errx(1, "truncated transfer item");
        if (out && fwrite(line, 1, n, out) != n)
            err(1, "write transfer index");
        line[n-1] = 0;
        struct entry e = parse(line);
        bool have = receive(&e, &source, &dest, plan, existing, writes);
        add(have ? &reused : &missing, e.size);
    }
    if (ferror(stdin))
        err(1, "read transfer index");
    yard_finish_writes(writes);
    finish(&source, false);
    /* A retry can reuse objects from a process killed before directory
     * sync. Flush every area again before acknowledging the stage. */
    finish(&dest, out != NULL);
    if (out) {
        seal(out);
        sync_dir(stage);
        close(stage);
    }
    if (vault >= 0) {
        if (!plan)
            sync_dir(vault);
        close(vault);
    }
    printf("%s %ju %ju %ju %ju\n", existing ? "existing" : plan ? "planned" : token,
           missing.objects, missing.bytes, reused.objects, reused.bytes);
}

static void marker(int dir, const char *name)
{
    seal(new_file(dir, name, 0600));
}

static void check(int vault, int gen, const char *expected, int out);

/* The base is an existing incremental generation. Only fixed area tags
 * and object IDs select paths. Each call leaves reusable complete objects
 * or a private index for the normal graph verification and publication. */
static void unpack(const char *path, const char *target, const char *member)
{
    if (!hex(target, 64))
        errx(1, "invalid pack destination");
    int vault = directory(AT_FDCWD, path);
    if (TEMP_FAILURE_RETRY(flock(vault, LOCK_EX)))
        err(1, "lock incremental vault");
    struct storage dest = pooled(vault, false);
    bool existing = exists(vault, target);
    if (member) {
        const char *area = strchr(tags, *member);
        if (!*member || !area || !hex(member+1, 64))
            errx(1, "invalid scoped pack member");
        yard_pack_member(dest.dir[area-tags], member+1, existing);
        puts("ok");
    } else if (existing) {
        /* Consume the supplied index and compare it with the published one. */
        int gen = directory(vault, target);
        check(vault, gen, target, -1);
        close(gen);
        puts("existing");
    } else {
        char token[33], raw[HEADER], id[65], head[65];
        header(raw, id, head);
        if (strcmp(target, id))
            errx(1, "pack index names another generation");
        int stage = yard_stage(vault, false, token);
        FILE *out = new_file(stage, "index", 0400);
        if (fwrite(raw, 1, HEADER, out) != HEADER)
            err(1, "write pack index");
        char line[512];
        while (fgets(line, sizeof line, stdin)) {
            size_t n = strlen(line);
            if (!n || line[n-1] != '\n' || fwrite(line, 1, n, out) != n)
                errx(1, "truncated pack index");
            line[n-1] = 0;
            struct entry e = parse(line);
            yard_member(dest.dir[e.area], e.id, -1, NULL, e.size, e.id, NULL);
        }
        if (ferror(stdin))
            err(1, "read pack index");
        seal(out);
        sync_dir(stage);
        close(stage);
        puts(token);
    }
    finish(&dest, false);
    close(vault);
}

/* Reconstruct the conventional runner layout in an unpublished directory.
 * Restore never links live files into the pool. */
static void restore_entry(struct entry e, int out, int from, struct yard_writes *writes)
{
    static const char *const dirs[AREAS] = {
        "runs", "store/blobs", "runs/.checkpoints/blobs", "runs/.adoptions/blobs",
        "runs/.checkpoints/snapshots", "store/snapshots"
    };
    int dir = directory(out, dirs[e.area]);
    const char *target = e.id;
    if (e.area == RECORD) {
        if (mkdirat(dir, e.key, 0700))
            err(1, "create restored attempt");
        int next = directory(dir, e.key);
        close(dir);
        dir = next;
        marker(dir, ".yard-attempt-v1");
        target = "state";
    }
    yard_member(from, e.id, dir, target, e.size, e.id, writes);
    if (e.area == RECORD)
        sync_dir(dir);
    close(dir);
}

/* Compare the stored index byte for byte. Only the supplied index has
 * been parsed by Slop. No filesystem paths are taken from the archive. */
static void check(int vault, int gen, const char *expected, int out)
{
    FILE *f = index_file(gen);
    char raw[HEADER], id[65], head[65];
    header(raw, id, head);
    if (expected && strcmp(id, expected))
        errx(1, "different generation");
    match(f, raw, HEADER);
    struct storage source = pooled(vault, false);
    if (out >= 0) {
        marker(out, "runs/.yard-runs-v1");
        marker(out, "runs/.adoptions/.yard-attempt-v1");
        FILE *pointer = new_file(out, "runs/.adoptions/state", 0600);
        if (fprintf(pointer, "%s\n", head) < 0)
            err(1, "write decision pointer");
        seal(pointer);
    }
    struct yard_writes *writes = out >= 0 ? yard_begin_writes() : NULL;
    char line[512];
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line);
        if (!n || line[n-1] != '\n')
            errx(1, "truncated transfer item");
        match(f, line, n);
        line[n-1] = 0;
        struct entry e = parse(line);
        int from = source.dir[e.area];
        if (out >= 0)
            restore_entry(e, out, from, writes);
        else
            yard_member(from, e.id, -1, NULL, e.size, e.id, NULL);
    }
    if (ferror(stdin) || fgetc(f) != EOF || ferror(f) || fclose(f))
        errx(1, "invalid transfer index end");
    yard_finish_writes(writes);
    finish(&source, false);
}

void yard_pool_restore(int vault, const char *id, int out)
{
    if (!hex(id, 64))
        errx(1, "invalid generation name");
    int gen = directory(vault, id);
    check(vault, gen, id, out);
    close(gen);
}

static void publish(char **argv)
{
    if (!hex(argv[3], 64) || !hex(argv[4], 32))
        errx(1, "invalid transfer publication");
    char stage[sizeof(STAGE) + 32];
    strcpy(stage, STAGE);
    strcat(stage, argv[4]);
    int vault = directory(AT_FDCWD, argv[2]);
    int gen = directory(vault, stage);
    struct stat st;
    if (fstat(gen, &st) || st.st_uid != geteuid() || (st.st_mode & 077))
        errx(1, "expected private transfer stage");
    check(vault, gen, argv[3], -1);
    sync_dir(gen);
    close(gen);
    puts(yard_publish(vault, stage, argv[3], false) ? "ok" : "existing");
    close(vault);
}

int yard_pool(int argc, char **argv)
{
    umask(0077);
    const char *op = argv[1];
    if ((argc == 5 && !strcmp(op, "pool-put")) || (argc == 4 && !strcmp(op, "pool-index"))) {
        unpack(argv[2], argv[3], argc == 5 ? argv[4] : NULL);
    } else if (argc == 5 && (!strcmp(op, "pool-stage") || !strcmp(op, "pool-plan") ||
                      !strcmp(op, "pool-send") || !strcmp(op, "pool-preview"))) {
        transfer(argv, !strcmp(op, "pool-send") || !strcmp(op, "pool-preview"),
                 !strcmp(op, "pool-plan") || !strcmp(op, "pool-preview"));
    } else if (argc == 3 && !strcmp(op, "pool-totals")) {
        int vault = directory(AT_FDCWD, argv[2]);
        totals(vault);
        close(vault);
    } else if (argc == 5 && !strcmp(op, "pool-publish")) {
        publish(argv);
    } else if (argc == 4 && (!strcmp(op, "pool-open") || !strcmp(op, "pool-check"))) {
        const char *name = argv[3];
        if (!hex(name, 64) && !stage_name(name))
            errx(1, "invalid generation name");
        int vault = directory(AT_FDCWD, argv[2]);
        int gen = directory(vault, name);
        if (!strcmp(op, "pool-open")) {
            if (exists(gen, "index")) {
                fclose(index_file(gen));
                puts("incremental");
            } else if (exists(vault, POOL)) {
                errx(1, "missing incremental index");
            } else {
                puts("full");
            }
        } else {
            check(vault, gen, stage_name(name) ? NULL : name, -1);
            puts("ok");
        }
        close(gen);
        close(vault);
    } else {
        errx(1, "invalid incremental operation");
    }
    if (fflush(stdout) == EOF || ferror(stdout))
        err(1, "incremental status");
    return 0;
}
