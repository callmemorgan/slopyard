#ifndef YARD_BACKUP_H
#define YARD_BACKUP_H

#include <stdint.h>

int yard_backup(int argc, char **argv);
void yard_member(int parent, const char *name, int dest, uintmax_t size, const char *expected);

#endif
