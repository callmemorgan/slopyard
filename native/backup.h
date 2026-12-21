#ifndef YARD_BACKUP_H
#define YARD_BACKUP_H

#include <stdint.h>
#include <stdbool.h>

int yard_backup(int argc, char **argv);
int yard_private(int argc, char **argv);
int yard_destination(const char *path, const char *vault, const char **leaf);
void yard_member(int parent, const char *name, int dest, const char *target,
                 uintmax_t size, const char *expected);

#define POOL ".yard-pool-v1"
int yard_pool(int argc, char **argv);
void yard_pool_restore(int vault, const char *id, int out);
int yard_vault(const char *path, const char *store, const char *runs, bool create);
int yard_stage(int parent, bool restore, char token[33]);
bool yard_publish(int parent, const char *name, const char *leaf, bool restore);
bool yard_receive(int from, const char *name, int dest, const char *id, uintmax_t size,
                  bool plan, bool existing);
void yard_pack_member(int dir, const char *id, bool existing);

#endif
