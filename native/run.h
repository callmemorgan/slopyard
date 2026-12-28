#ifndef YARD_RUN_H
#define YARD_RUN_H

/* Shared by the locked Slop process and its host helpers. */
#define ATTEMPT_FD 198

int yard_session(int argc, char **argv);
void yard_check_digest(const char *program);
void yard_input_digest(const char *path);
void yard_check_run(const char *root, const char *program, const char *expected,
                    int count, char **inputs);

#endif
