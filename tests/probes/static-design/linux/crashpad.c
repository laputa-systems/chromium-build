#define _GNU_SOURCE
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>

struct __attribute__((packed)) exception_information {
    uint64_t siginfo_address;
    uint64_t context_address;
    pid_t thread_id;
};

static struct exception_information exception;
static pid_t handler_pid;
static int ready_to_trace;

static void dump(int signal_number, siginfo_t *info, void *context) {
    (void)signal_number;
    exception.siginfo_address = (uintptr_t)info;
    exception.context_address = (uintptr_t)context;
    ssize_t sent = write(ready_to_trace, "1", 1);
    close(ready_to_trace);
    int status;
    if (waitpid(handler_pid, &status, 0) != handler_pid ||
        !WIFEXITED(status) || sent != 1)
        _exit(2);
    _exit(WEXITSTATUS(status));
}

int main(int argc, char **argv) {
    if (argc != 3)
        return 2;

    exception.thread_id = gettid();
    char trace_option[80];
    snprintf(trace_option, sizeof(trace_option), "--trace-parent-with-exception=0x%" PRIxPTR,
             (uintptr_t)&exception);
    struct sigaction action = {.sa_sigaction = dump, .sa_flags = SA_SIGINFO};
    if (sigemptyset(&action.sa_mask) || sigaction(SIGUSR1, &action, NULL))
        return 2;

    int ready[2];
    if (pipe(ready))
        return 2;
    ready_to_trace = ready[1];
    handler_pid = fork();
    if (handler_pid == 0) {
        close(ready[1]);
        char token;
        ssize_t received = read(ready[0], &token, 1);
        close(ready[0]);
        if (received != 1)
            _exit(2);
        execl(argv[1], argv[1], "--database", argv[2], trace_option, (char *)NULL);
        _exit(2);
    }

    close(ready[0]);
    if (handler_pid > 0 && !prctl(PR_SET_PTRACER, (unsigned long)handler_pid, 0L, 0L, 0L))
        raise(SIGUSR1);
    close(ready[1]);
    if (handler_pid > 0)
        waitpid(handler_pid, NULL, 0);
    return 2;
}
