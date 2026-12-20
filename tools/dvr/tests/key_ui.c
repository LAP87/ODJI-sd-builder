/* Host-only fake dji_glasses process that calls the preloaded key hook. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdbool.h>
#include <stdio.h>
#include <unistd.h>

int main(void)
{
    usleep(300000);
    void (*key)(void *, bool, unsigned char) =
        (void (*)(void *, bool, unsigned char))dlsym(
            RTLD_DEFAULT, "_ZN11GlassCoolie27handleRecordCaptureKeyEventEbh");
    if (!key) {
        fprintf(stderr, "KEY_TEST no symbol\n");
        return 1;
    }
    key(NULL, false, 4);
    usleep(200000);
    key(NULL, false, 4);
    fprintf(stderr, "KEY_TEST done\n");
    usleep(100000);
    return 0;
}
