#ifndef YARD_BACKUP_H
#define YARD_BACKUP_H

#include <stdint.h>
#include <stdbool.h>

int yard_backup(int argc, char **argv);
int yard_private(int argc, char **argv);
int yard_destination(const char *path, const char *vault, const char **leaf);
/* Keep pool directory descriptors open until yard_finish_writes returns. */
struct yard_writes;
struct yard_writes *yard_begin_writes(void);
void yard_finish_writes(struct yard_writes *writes);
void yard_member(int parent, const char *name, int dest, const char *target,
                 uintmax_t size, const char *expected, struct yard_writes *writes);

#define POOL ".yard-pool-v1"
int yard_pool(int argc, char **argv);
void yard_pool_restore(int vault, const char *id, int out);
int yard_vault(const char *path, const char *store, const char *runs, bool create);
int yard_stage(int parent, bool restore, char token[33]);
bool yard_publish(int parent, const char *name, const char *leaf, bool restore);
bool yard_receive(int from, const char *name, int dest, const char *id, uintmax_t size,
                  bool plan, bool existing, struct yard_writes *writes);
void yard_pack_member(int dir, const char *id, bool existing);

#endif
