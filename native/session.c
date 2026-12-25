#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "dirs.h"
#include "run.h"
#include <dirent.h>
#include <limits.h>
#include <stdio.h>
#include <stdint.h>
#include <sys/file.h>

/* The locked Slop process and its helpers share one open file description.
 * No global runner lock is held while an attempt is working or checking. */
#define LIMIT 65536
#define RUN_MARK ".yard-runs-v1"
#define JOB_MARK ".yard-attempt-v1"

static void validate_key(const char *key)
{
    const char alnum[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    if (!*key || !strchr(alnum, *key) || strlen(key) > 128)
        errx(1, "invalid attempt name");
    for (const char *p = key; *p; ++p)
        if (!strchr(alnum, *p) && !strchr("._-", *p))
            errx(1, "invalid attempt name");
}

/* A marker is an empty, private file. Only an empty directory owned by
 * this runner can be claimed. The root lock serializes first use. */
static void marker_at(int dir, const char *marker, bool create, bool archive)
{
    struct stat st;
    if (fstat(dir, &st) < 0 || !S_ISDIR(st.st_mode) || (!archive && st.st_uid != geteuid()))
        errx(1, "expected a runner-owned directory");
    if (fstatat(dir, marker, &st, AT_SYMLINK_NOFOLLOW) == 0) {
        if (!S_ISREG(st.st_mode) || (!archive && st.st_uid != geteuid()) || st.st_size != 0)
            errx(1, "invalid runner marker %s", marker);
        return;
    }
    if (archive || !create || errno != ENOENT)
        errx(1, "missing runner marker %s", marker);
    DIR *entries = fdopendir(directory(dir, "."));
    if (!entries)
        err(1, "reading runner directory");
    if (next_entry(entries))
        errx(1, "refusing to claim a nonempty directory");
    closedir(entries);
    if (fchmod(dir, 0700) < 0)
        err(1, "make runner directory private");
    int fd = openat(dir, marker, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    if (fd < 0 || fsync(fd) < 0 || close(fd) < 0)
        err(1, "create runner marker");
    sync_dir(dir);
}

static void owned(int dir, const char *marker, bool create)
{
    marker_at(dir, marker, create, false);
}

static void lock_and_exec(int argc, char **argv)
{
    const char *key = argv[4], *op = argv[5];
    /* The decision lock uses the same atomic state installation as an
     * attempt, in a directory that cannot be named by an attempt key. */
    bool decision = !strcmp(key, ".adoptions");
    if (!decision)
        validate_key(key);
    bool create = decision ? !strcmp(op, "seed") :
        !strcmp(op, "start") || !strcmp(op, "resume") || !strcmp(op, "recheck") ||
        !strcmp(op, "replay") || !strcmp(op, "undo") || !strcmp(op, "propose") || !strcmp(op, "combine") ||
        !strcmp(op, "reconcile");
    int store = directory(AT_FDCWD, argv[2]);
    close(directory(store, "blobs"));
    close(directory(store, "snapshots"));
    int runs = separate_directory(argv[3], argv[2], create);
    struct stat a, b;
    if (fstat(store, &a) || fstat(runs, &b) || (a.st_dev == b.st_dev && a.st_ino == b.st_ino))
        errx(1, "expected separate store and runner directories");
    close(store);

    if (TEMP_FAILURE_RETRY(flock(runs, LOCK_EX)) < 0)
        err(1, "lock runner directory");
    owned(runs, RUN_MARK, create);
    int dir = create ? make_directory(runs, key) : directory(runs, key);
    owned(dir, JOB_MARK, create);
    close(runs);
    if (TEMP_FAILURE_RETRY(flock(dir, LOCK_EX)) < 0 || dup2(dir, ATTEMPT_FD) < 0)
        err(1, "lock attempt");
    if (dir != ATTEMPT_FD)
        close(dir);
    if (fcntl(ATTEMPT_FD, F_SETFD, 0) < 0)
        err(1, "inherit attempt lock");

    char *exe = realpath("/proc/self/exe", NULL);
    if (!exe || !strrchr(exe, '/'))
        err(1, "locate Yard");
    char *command;
    if (asprintf(&command, "%s/yard", dirname(exe)) < 0)
        err(1, "build command path");
    char **args = calloc((size_t)argc + 2, sizeof *args);
    if (!args)
        err(1, "allocate command");
    args[0] = command;
    args[1] = decision ? "__adoption" : "__attempt";
    args[2] = argv[5];
    args[3] = realpath(argv[2], NULL);
    args[4] = realpath(argv[3], NULL);
    args[5] = argv[4];
    if (!args[3] || !args[4])
        err(1, "resolve attempt paths");
    for (int i = 6; i < argc; i++)
        args[i] = argv[i];
    execv(command, args);
    err(1, "launch Yard");
}

static size_t read_all(int fd, char *data)
{
    size_t used = 0;
    while (used <= LIMIT) {
        ssize_t n = TEMP_FAILURE_RETRY(read(fd, data + used, LIMIT + 1 - used));
        if (n < 0)
            err(1, "read attempt record");
        if (!n)
            break;
        used += (size_t)n;
    }
    if (!used || used > LIMIT)
        errx(1, "invalid attempt record size");
    return used;
}

static void write_all(int fd, const char *data, size_t remaining)
{
    while (remaining) {
        ssize_t n = TEMP_FAILURE_RETRY(write(fd, data, remaining));
        if (n <= 0)
            err(1, "write attempt record");
        data += n;
        remaining -= (size_t)n;
    }
}

static void read_state(int dir)
{
    int fd = openat(dir, "state", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    if (fd < 0 && errno == ENOENT) {
        struct stat st;
        if (!fstatat(dir, "work", &st, AT_SYMLINK_NOFOLLOW) || errno != ENOENT)
            errx(1, "workspace exists without its attempt record");
        return;
    }
    struct stat st;
    if (fd < 0 || fstat(fd, &st) < 0 || !S_ISREG(st.st_mode))
        errx(1, "expected a regular attempt record");
    char data[LIMIT + 1];
    size_t n = read_all(fd, data);
    close(fd);
    write_all(STDOUT_FILENO, data, n);
}

static void write_state(void)
{
    char data[LIMIT + 1];
    size_t n = read_all(STDIN_FILENO, data);
    // A crashed writer may have left its private staging file.
    if (unlinkat(ATTEMPT_FD, ".state.tmp", 0) < 0 && errno != ENOENT)
        err(1, "clear private state staging file");
    int fd = openat(ATTEMPT_FD, ".state.tmp", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0)
        err(1, "stage attempt record");
    write_all(fd, data, n);
    if (fsync(fd) < 0 || close(fd) < 0 || renameat(ATTEMPT_FD, ".state.tmp", ATTEMPT_FD, "state") < 0)
        err(1, "install attempt record");
    sync_dir(ATTEMPT_FD);
}

int yard_session(int argc, char **argv)
{
    if (argc >= 6 && !strcmp(argv[1], "lock"))
        lock_and_exec(argc, argv);
    if (argc == 4) {
        const char *op = argv[1];
        bool head = !strcmp(op, "inspect") || !strcmp(op, "archive-head") || !strcmp(op, "backup-head");
        if (!head && strcmp(op, "read") && strcmp(op, "archive-read") && strcmp(op, "backup-read"))
            errx(1, "invalid record operation");
        /* Only read-only archive validation may see a different source
         * UID. Every activated runner has locally owned files. */
        bool archive = !strncmp(op, "archive-", 8);
        bool backup = !strncmp(op, "backup-", 7);
        if (head)
            close(directory(AT_FDCWD, argv[2]));
        else
            validate_key(argv[3]);
        int runs = head ? separate_directory(argv[3], argv[2], false)
                        : directory(AT_FDCWD, argv[2]);
        /* These short probes catch a busy runner. They cannot replace
         * draining all workers and store writers before taking a backup. */
        if (backup && flock(runs, LOCK_SH | LOCK_NB) < 0)
            err(1, "runner is busy");
        marker_at(runs, RUN_MARK, false, archive);
        int dir = directory(runs, head ? ".adoptions" : argv[3]);
        if (backup && flock(dir, LOCK_SH | LOCK_NB) < 0)
            err(1, "runner record is busy");
        marker_at(dir, JOB_MARK, false, archive);
        read_state(dir);
        close(dir);
        close(runs);
        return 0;
    }
    owned(ATTEMPT_FD, JOB_MARK, false);
    if (flock(ATTEMPT_FD, LOCK_EX | LOCK_NB) < 0)
        err(1, "attempt lock");
    if (argc == 2 && !strcmp(argv[1], "read"))
        read_state(ATTEMPT_FD);
    else if (argc == 2 && !strcmp(argv[1], "write"))
        write_state();
    else if (argc == 3 && !strcmp(argv[1], "wipe") &&
             (!strcmp(argv[2], "work") || !strcmp(argv[2], "check"))) {
        remove_private_tree(ATTEMPT_FD, argv[2], true);
        sync_dir(ATTEMPT_FD);
    } else
        errx(1, "invalid runner operation");
    return 0;
}
