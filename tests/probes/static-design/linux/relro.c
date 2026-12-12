#include <stdint.h>
#include <stdio.h>

static int answer(void) { return 42; }

__attribute__((section(".data.rel.ro")))
int (*const table[])(void) = {answer};

int main(void) {
    FILE *maps = fopen("/proc/self/maps", "r");
    if (!maps)
        return 2;

    char line[1024];
    int result = 2;
    while (fgets(line, sizeof(line), maps)) {
        unsigned long start, end;
        char permissions[5];
        if (sscanf(line, "%lx-%lx %4s", &start, &end, permissions) == 3 &&
            start <= (uintptr_t)table && (uintptr_t)table < end) {
            printf("table=%p answer=%d mapping=%s", (const void *)table,
                   table[0](), line);
            result = permissions[1] == 'w';
            break;
        }
    }
    fclose(maps);
    return result;
}
