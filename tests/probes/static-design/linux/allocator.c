#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

static _Atomic unsigned allocations;
static _Atomic unsigned releases;

struct block {
    size_t length;
    max_align_t alignment;
};

void *malloc(size_t size) {
    if (size > (size_t)-1 - sizeof(struct block))
        return NULL;
    size_t length = sizeof(struct block) + size;
    struct block *block = mmap(NULL, length, PROT_READ | PROT_WRITE,
                               MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (block == MAP_FAILED)
        return NULL;
    block->length = length;
    ++allocations;
    return block + 1;
}

void free(void *pointer) {
    if (pointer) {
        struct block *block = (struct block *)pointer - 1;
        munmap(block, block->length);
        ++releases;
    }
}

void *calloc(size_t count, size_t size) {
    if (count && size > (size_t)-1 / count)
        return NULL;
    return malloc(count * size);
}

void *realloc(void *pointer, size_t size) {
    void *replacement = malloc(size);
    if (pointer && replacement) {
        struct block *block = (struct block *)pointer - 1;
        size_t old_size = block->length - sizeof(*block);
        memcpy(replacement, pointer, old_size < size ? old_size : size);
        free(pointer);
    }
    return replacement;
}

static void *copy_in_thread(void *input) {
    return strdup(input);
}

int main(void) {
    unsigned before = allocations;
    char *copy = strdup("musl");
    unsigned strdup_allocations = allocations - before;
    if (!copy || strcmp(copy, "musl") || !strdup_allocations)
        return 1;

    char input[] = "line\n";
    FILE *stream = fmemopen(input, sizeof(input) - 1, "r");
    if (!stream)
        return 1;
    char *line = NULL;
    size_t capacity = 0;
    before = allocations;
    ssize_t length = getline(&line, &capacity, stream);
    unsigned getline_allocations = allocations - before;
    if (length != 5 || strcmp(line, input) || !getline_allocations)
        return 1;

    pthread_t thread;
    void *thread_copy;
    before = allocations;
    if (pthread_create(&thread, NULL, copy_in_thread, copy) ||
        pthread_join(thread, &thread_copy))
        return 1;
    unsigned thread_allocations = allocations - before;
    if (!thread_copy || strcmp(thread_copy, copy) || !thread_allocations)
        return 1;

    unsigned frees_before = releases;
    free(thread_copy);
    free(line);
    free(copy);
    unsigned public_frees = releases - frees_before;
    printf("strdup=%u getline=%u thread=%u frees=%u\n",
           strdup_allocations, getline_allocations, thread_allocations, public_frees);
    fclose(stream);
    return public_frees != 3;
}
