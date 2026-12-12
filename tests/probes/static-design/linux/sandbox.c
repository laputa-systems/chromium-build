#define _GNU_SOURCE
#include <errno.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <sched.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static int namespace_id(const char *path, char id[64]) {
    ssize_t length = readlink(path, id, 63);
    if (length < 0)
        return -1;
    id[length] = '\0';
    return 0;
}

int main(void) {
    const char *paths[] = {"/proc/self/ns/user", "/proc/self/ns/pid", "/proc/self/ns/net"};
    char before[3][64], after[3][64];
    if (geteuid() == 0)
        return 2;
    for (size_t i = 0; i < 3; ++i)
        if (namespace_id(paths[i], before[i]))
            return 2;

    if (unshare(CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET)) {
        perror("unshare");
        return 2;
    }

    pid_t child = fork();
    if (child < 0) {
        perror("fork");
        return 2;
    }
    if (child > 0) {
        int status;
        return waitpid(child, &status, 0) == child && WIFEXITED(status)
                   ? WEXITSTATUS(status) : 2;
    }

    for (size_t i = 0; i < 3; ++i) {
        if (namespace_id(paths[i], after[i]))
            return 2;
        printf("%s %s -> %s\n", paths[i], before[i], after[i]);
    }

    struct sock_filter instructions[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_getppid, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog filter = {
        .len = sizeof(instructions) / sizeof(instructions[0]),
        .filter = instructions,
    };
    if (prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) ||
        prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &filter)) {
        perror("prctl");
        return 2;
    }
    long parent = syscall(SYS_getppid);
    int error = errno;
    int nnp = prctl(PR_GET_NO_NEW_PRIVS, 0L, 0L, 0L, 0L);
    int seccomp = prctl(PR_GET_SECCOMP, 0L, 0L, 0L, 0L);
    printf("pid=%ld no_new_privs=%d seccomp=%d getppid=%ld errno=%d\n",
           (long)getpid(), nnp, seccomp, parent, error);
    for (size_t i = 0; i < 3; ++i)
        if (!strcmp(before[i], after[i]))
            return 2;
    return !(getpid() == 1 && nnp == 1 && seccomp == 2 && parent == -1 && error == EPERM);
}
