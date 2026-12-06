// va48 COMMAND [ARG...]: run COMMAND with the full 48-bit address space.
// The Onigiri kernel lays every task out as a 39-bit kernel would (stack, mmap base and
// libraries below 512 GB) and maps above that only for an mmap hint above it. va48 sets the
// ADDR_FULL_VA personality flag (CONFIG_ARM64_VA39_MAP_WINDOW) so COMMAND, and every process it
// starts, gets the 48-bit layout instead: for allocators like tcmalloc that mmap without a hint.
// Exits 127 when COMMAND is not found and 126 when it cannot run, like a shell.
//
// Build: aarch64-linux-android30-clang -O2 -s -o ../system/bin/va48 va48.c
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/personality.h>
#include <unistd.h>

#define ADDR_FULL_VA 0x10000000

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: va48 COMMAND [ARG...]\n");
        return 2;
    }
    int persona = personality(0xffffffff);
    if (persona == -1 || personality(persona | ADDR_FULL_VA) == -1) {
        fprintf(stderr, "va48: personality: %s\n", strerror(errno));
        return 126;
    }
    execvp(argv[1], argv + 1);
    int err = errno;
    fprintf(stderr, "va48: %s: %s\n", argv[1], strerror(err));
    return err == ENOENT ? 127 : 126;
}
