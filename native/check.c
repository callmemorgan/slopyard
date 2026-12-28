#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "run.h"
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <openssl/evp.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#ifndef YARD_CHECK_TIMEOUT_SECONDS
#define YARD_CHECK_TIMEOUT_SECONDS 30
#endif
#ifndef MFD_EXEC
#define MFD_EXEC 0x0010U
#endif

static volatile sig_atomic_t interrupted;
static const int forwarded[] = {SIGHUP, SIGINT, SIGQUIT, SIGTERM};
#define FORWARDED (sizeof(forwarded) / sizeof(forwarded[0]))

static void on_signal(int sig)
{
    (void)sig;
    interrupted = 1;
}

/* Open an absolute path to an executable regular file. Symlinks resolve. */
static int open_program(const char *program)
{
    if (!program || program[0] != '/') {
        errno = EINVAL;
        return -1;
    }
    int fd = open(program, O_RDONLY | O_CLOEXEC | O_NOCTTY | O_NONBLOCK);
    struct stat st;
    if (fd < 0)
        return -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) &&
        faccessat(fd, "", X_OK, AT_EMPTY_PATH | AT_EACCESS) == 0)
        return fd;
    close(fd);
    errno = EACCES;
    return -1;
}

/* Hash everything readable from fd into hex (65 bytes), copying it to copy
 * when copy >= 0. Returns false on any read, write or hashing error. */
static bool hash(int fd, int copy, char hex[65])
{
    unsigned char buf[65536], md[32];
    unsigned int mdlen = 0;
    bool ok = false;
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    if (!ctx || EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) != 1)
        goto out;
    for (;;) {
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            goto out;
        if (n == 0)
            break;
        if (EVP_DigestUpdate(ctx, buf, (size_t)n) != 1)
            goto out;
        for (ssize_t done = 0; copy >= 0 && done < n;) {
            ssize_t w = write(copy, buf + done, (size_t)(n - done));
            if (!w || (w < 0 && errno != EINTR))
                goto out;
            if (w > 0)
                done += w;
        }
    }
    if (EVP_DigestFinal_ex(ctx, md, &mdlen) != 1 || mdlen != sizeof(md))
        goto out;
    for (int i = 0; i < 32; i++)
        snprintf(hex + 2 * i, 3, "%02x", md[i]);
    ok = true;
out:
    EVP_MD_CTX_free(ctx);
    return ok;
}

void yard_check_digest(const char *program)
{
    char hex[65];
    int fd = open_program(program);
    if (fd < 0)
        err(1, "check program %s", program ? program : "(null)");
    if (!hash(fd, -1, hex))
        err(1, "check program %s", program);
    close(fd);
    printf("%s\n", hex);
    if (fflush(stdout) != 0)
        err(1, "stdout");
}

/* Explicit, trusted file locators may point through symlinks, like
 * checker paths. Never try to drain a pipe or read a device as a file. */
static bool input_pin(const char *path, char pin[66])
{
    if (path[0] != '/')
        return false;
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOCTTY | O_NONBLOCK);
    if (fd < 0)
        return false;
    struct stat st;
    bool ok = !fstat(fd, &st) && S_ISREG(st.st_mode) && hash(fd, -1, pin + 1);
    if (ok)
        pin[0] = (st.st_mode & 0111) ? 'x' : 'f';
    close(fd);
    return ok;
}

void yard_input_digest(const char *path)
{
    char pin[66];
    puts(input_pin(path, pin) ? pin : "-");
    if (fflush(stdout) != 0)
        err(1, "stdout");
}

static bool valid_id(const char *id)
{
    if (!id || strlen(id) != 64)
        return false;
    for (const char *p = id; *p; p++)
        if (!((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'f')))
            return false;
    return true;
}

/* A sealed in-memory copy of exactly the bytes that matched expected, so a
 * later change to the file on disk cannot alter what runs. */
static int checked_copy(const char *program, const char *expected)
{
    char hex[65];
    int fd = open_program(program);
    if (fd < 0)
        return -1;
    unsigned flags = MFD_CLOEXEC | MFD_ALLOW_SEALING;
    int mem = memfd_create("yard-check", flags | MFD_EXEC);
    if (mem < 0 && errno == EINVAL)
        mem = memfd_create("yard-check", flags);
    bool ok = mem >= 0 && hash(fd, mem, hex) && strcmp(hex, expected) == 0 &&
              fchmod(mem, 0500) == 0 &&
              fcntl(mem, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_SHRINK |
                                          F_SEAL_GROW | F_SEAL_WRITE) == 0;
    close(fd);
    if (!ok && mem >= 0)
        close(mem);
    return ok ? mem : -1;
}

static void child(int root, int mem, int report, const char *program, pid_t parent)
{
    char *argv[] = {(char *)program, NULL};
    extern char **environ;
    int null = open("/dev/null", O_RDWR | O_CLOEXEC);
    int flags = fcntl(mem, F_GETFD);
    sigset_t none;

    setpgid(0, 0);
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    if (getppid() != parent)
        _exit(127);
    for (int sig = 1; sig < NSIG; sig++)
        signal(sig, SIG_DFL);
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK, &none, NULL);
    /* Scripts are reopened by their interpreter as /dev/fd/N. */
    if (null >= 0 && dup2(null, 0) == 0 && dup2(null, 1) == 1 && dup2(null, 2) == 2 &&
        fchdir(root) == 0 && flags >= 0 && fcntl(mem, F_SETFD, flags & ~FD_CLOEXEC) == 0)
        fexecve(mem, argv, environ);
    int e = errno;
    ssize_t ignored = write(report, &e, sizeof(e));
    (void)ignored;
    _exit(127);
}

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static const char *supervise(pid_t pid, unsigned int seconds)
{
    double deadline = now() + seconds;
    bool killed = false;
    siginfo_t info;
    for (;;) {
        memset(&info, 0, sizeof(info));
        if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
            if (errno == EINTR)
                continue;
            kill(-pid, SIGKILL);
            kill(pid, SIGKILL);
            while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {
            }
            return "unavailable";
        }
        if (info.si_pid == pid)
            break;
        if (!killed && (interrupted || now() >= deadline)) {
            kill(-pid, SIGKILL);
            killed = true;
        }
        struct timespec tick = {0, 10 * 1000 * 1000};
        nanosleep(&tick, NULL);
    }
    /* The zombie still holds the group id: clear any leftovers in it. */
    kill(-pid, SIGKILL);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {
    }
    if (killed || info.si_code != CLD_EXITED)
        return "interrupted";
    return info.si_status == 0 ? "passed" : "failed";
}

static const char *run(const char *root, const char *program, const char *expected)
{
    int report[2] = {-1, -1}, dir = -1, mem = -1;
    struct sigaction act, old[FORWARDED];
    sigset_t block, saved;
    const char *result = "unavailable";
    unsigned int seconds = YARD_CHECK_TIMEOUT_SECONDS;
    const char *limit = getenv("YARD_CHECK_TIMEOUT_SECONDS");
    if (limit) {
        if (!*limit || strlen(limit) > 4 || strspn(limit, "0123456789") != strlen(limit))
            return result;
        seconds = (unsigned int)strtoul(limit, NULL, 10);
        if (!seconds || seconds > 3600)
            return result;
    }

    if (!root || root[0] != '/' || !valid_id(expected))
        return result;
    dir = open(root, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0 || (mem = checked_copy(program, expected)) < 0 ||
        pipe2(report, O_CLOEXEC) < 0 || setenv("PWD", root, 1) < 0)
        goto out;

    interrupted = 0;
    memset(&act, 0, sizeof(act));
    act.sa_handler = on_signal;
    sigemptyset(&act.sa_mask);
    sigemptyset(&block);
    for (size_t i = 0; i < FORWARDED; i++) {
        sigaddset(&block, forwarded[i]);
        sigaction(forwarded[i], &act, &old[i]);
    }
    sigprocmask(SIG_BLOCK, &block, &saved);
    fflush(NULL);
    pid_t parent = getpid();
    pid_t pid = fork();
    if (pid == 0)
        child(dir, mem, report[1], program, parent);
    if (pid > 0)
        setpgid(pid, pid);
    sigprocmask(SIG_SETMASK, &saved, NULL);
    if (pid > 0) {
        int e;
        ssize_t n;
        close(report[1]);
        report[1] = -1;
        /* The child can stall before exec closes the pipe. Supervise it
         * first. The only report is a single errno, which fits even if
         * the parent does not read until after the child is reaped. */
        const char *status = supervise(pid, seconds);
        do
            n = read(report[0], &e, sizeof(e));
        while (n < 0 && errno == EINTR && !interrupted);
        result = n == 0 ? status : "unavailable";
    }
    for (size_t i = 0; i < FORWARDED; i++)
        sigaction(forwarded[i], &old[i], NULL);
out:
    if (report[0] >= 0)
        close(report[0]);
    if (report[1] >= 0)
        close(report[1]);
    if (mem >= 0)
        close(mem);
    if (dir >= 0)
        close(dir);
    return result;
}

/* Check every declared dependency immediately before and after a run.
 * This detects persistent changes, not transient substitutions during a
 * check. The operator remains responsible for a stable environment. */
static const char *changed(int count, char **inputs)
{
    for (int i = 0; i < count; ++i) {
        char pin[66];
        if (!input_pin(inputs[3*i+1], pin) || strcmp(pin, inputs[3*i+2]))
            return inputs[3*i];
    }
    return NULL;
}

/* Nested runners may inherit an outer check's roles. Only bindings in
 * this check's plan may appear under the reserved YARD_INPUT_ prefix. */
static void clear_input_paths(void)
{
    const char prefix[] = "YARD_INPUT_";
    for (char **p = environ; p && *p;) {
        const char *eq = strchr(*p, '=');
        if (!eq || strncmp(*p, prefix, sizeof(prefix) - 1)) {
            ++p;
            continue;
        }
        char *name = strndup(*p, (size_t)(eq - *p));
        if (!name || unsetenv(name) < 0)
            err(1, "clear inherited input path");
        free(name);
        /* unsetenv may have moved the environment. */
        p = environ;
    }
}

void yard_check_run(const char *root, const char *program, const char *expected,
                    int count, char **inputs)
{
    clear_input_paths();
    for (int i = 0; i < count; ++i) {
        const char *name = inputs[3*i];
        char key[sizeof("YARD_INPUT_") + 64];
        if (!*name || strlen(name) > 64 || strchr(name, '='))
            errx(1, "invalid input name");
        snprintf(key, sizeof key, "YARD_INPUT_%s", name);
        if (setenv(key, inputs[3*i+1], 1))
            err(1, "set input path");
    }
    const char *drift = changed(count, inputs);
    const char *result = NULL;
    if (!drift) {
        result = run(root, program, expected);
        drift = changed(count, inputs);
    }
    if (drift)
        printf("input:%s\n", drift);
    else
        puts(result);
    if (fflush(stdout) != 0)
        err(1, "stdout");
}
