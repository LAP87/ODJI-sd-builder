/* Host-only mock RecordManager + media_recorder_get/set_param symbols for
 * exercising odji-dvr-hook.c under LD_PRELOAD.
 * Build: gcc -shared -fPIC -O2 -Wall -Wextra -o mock_rm.so mock_rm.c
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { uint32_t mask, id; uint8_t body[592]; } rec_param_t;
typedef struct { uint8_t bytes[0x48]; } rm_t;

static rm_t rm_obj;
static void *fake_handle = (void *)0x1234;
static int init_flag = 1;
static int state = 1;
static uint32_t rec_id = 0;
static uint32_t fps_num = 50000, fps_den = 1000;

__attribute__((constructor))
static void mock_init(void)
{
    memcpy(rm_obj.bytes + 0x18, &fake_handle, sizeof fake_handle);
    const char *env_id = getenv("MOCK_RM_INIT_ID");
    uint32_t id = (env_id && *env_id) ? (uint32_t)strtoul(env_id, NULL, 0) : 0;
    rec_id = id;
    memcpy(rm_obj.bytes + 0x2c, &id, 4);
    rm_obj.bytes[8] = (uint8_t)init_flag;
}

__attribute__((visibility("default"))) void *mock_mInstance __asm__("_ZN13RecordManager9mInstanceE") = &rm_obj;

__attribute__((visibility("default"))) void *mock_getInstance(void) __asm__("_ZN13RecordManager11getInstanceEv");
void *mock_getInstance(void) { return &rm_obj; }

__attribute__((visibility("default"))) int mock_start(void *this) __asm__("_ZN13RecordManager11startRecordEv");
int mock_start(void *this)
{
    (void)this;
    uint32_t raw = 0;
    memcpy(&raw, rm_obj.bytes + 0x2c, 4);
    state = 3;
    fprintf(stderr, "MOCK_RM start id=%u\n", raw);
    return 0;
}

__attribute__((visibility("default"))) int mock_stop(void *this) __asm__("_ZN13RecordManager10stopRecordEv");
int mock_stop(void *this) { (void)this; state = 1; fprintf(stderr, "MOCK_RM stop\n"); return 0; }

__attribute__((visibility("default"))) int mock_state(void *this) __asm__("_ZN13RecordManager11getRecStateEv");
int mock_state(void *this) { (void)this; return state; }

__attribute__((visibility("default"))) int mock_initstate(void *this) __asm__("_ZN13RecordManager12getInitStateEv");
int mock_initstate(void *this) { (void)this; return init_flag; }

#ifndef MOCK_NO_GET_SET_ID
__attribute__((visibility("default"))) uint32_t mock_getid(void *this) __asm__("_ZN13RecordManager18getGogglesRecordIDEv");
uint32_t mock_getid(void *this) { (void)this; return rec_id; }

__attribute__((visibility("default"))) void mock_setid(void *this, uint32_t id) __asm__("_ZN13RecordManager18setGogglesRecordIDE21media_rec_record_id_e");
void mock_setid(void *this, uint32_t id)
{
    (void)this;
    rec_id = id;
    memcpy(rm_obj.bytes + 0x2c, &id, 4);
}
#endif

__attribute__((visibility("default"))) int media_recorder_get_param(void *h, rec_param_t *p)
{
    (void)h;
    if (!p) return -1003;
    if (p->mask & 0x10) {
        const char *abi = getenv("MOCK_ABI");
        size_t po = (abi && !strcmp(abi, "g2")) ? 0x50 : 0x54;
        snprintf((char *)p + po, 256, "/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MP4");
    }
    if (p->mask & 0x40) {
        memcpy((uint8_t *)p + 0x30, &fps_num, 4);
        memcpy((uint8_t *)p + 0x34, &fps_den, 4);
    }
    fprintf(stderr, "MOCK_RM get id=%d mask=0x%x\n", p->id, p->mask);
    return 0;
}

__attribute__((visibility("default"))) int media_recorder_set_param(void *h, rec_param_t *p)
{
    (void)h;
    if (!p) return -1003;
    if (p->mask & 0x40) {
        memcpy(&fps_num, (uint8_t *)p + 0x30, 4);
        memcpy(&fps_den, (uint8_t *)p + 0x34, 4);
    }
    fprintf(stderr, "MOCK_RM set id=%d mask=0x%x fps=%u/%u\n", p->id, p->mask, fps_num, fps_den);
    return 0;
}
