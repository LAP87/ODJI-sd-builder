/* Host-only mock of N3 libMediaRecorderClient's C API for testing odji-dvrctl.
 * Build: gcc -shared -fPIC -O2 -Wall -Wextra -o libMediaRecorderClient.so mock_media_recorder_client.c
 */
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef uint32_t u32;
typedef int32_t s32;
typedef uint8_t u8;

typedef struct {
    u32 mask;
    s32 id;
    u8 body[592];
} rec_param_t;

typedef struct {
    int type;
    int pad;
    void *cb_time, *cb_status, *cb_error, *cb_died, *ctx;
} cfg_t;

typedef struct {
    int magic;
    int state;
    int id_in_use;
    int dev, filetype, status;
    u32 w, h, fps_num, fps_den, bitrate, volume, maxdur, venc, vch, ach;
    char path[256];
    int external;
    int next_file;
} client_t;

static void mock_log(const char *fmt, ...)
{
    const char *p = getenv("MOCK_LOG");
    if (!p || !*p) return;
    FILE *f = fopen(p, "a");
    if (!f) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
    fclose(f);
}

#define MAGIC 0x4e334456

int media_recorder_create(void **out, void *cfgv)
{
    cfg_t *c = (cfg_t *)cfgv;
    if (!out || !c) return -1003;
    if (c->type != 0 && c->type != 1) {
        mock_log("create bad_type=%d", c->type);
        return -1003;
    }
    if (!c->cb_time || !c->cb_status || !c->cb_error) {
        mock_log("create missing_callbacks");
        return -1003;
    }
    client_t *cl = calloc(1, sizeof *cl);
    if (!cl) return -1001;
    cl->magic = MAGIC;
    cl->state = 1;
    cl->id_in_use = 0;
    cl->dev = 1;
    cl->filetype = 0;
    cl->status = 1;
    cl->w = 1920; cl->h = 1080;
    cl->fps_num = 50000; cl->fps_den = 1000;
    cl->bitrate = 30000000;
    cl->venc = 7;
    cl->vch = 0; cl->ach = 0;
    cl->next_file = 1;
    *out = cl;
    mock_log("create type=%d handle=%p", c->type, (void *)cl);
    return 0;
}

int media_recorder_destroy(void *h)
{
    client_t *cl = h;
    if (!cl || cl->magic != MAGIC) return -1003;
    mock_log("destroy handle=%p state=%d path=%s", h, cl->state, cl->path);
    cl->magic = 0;
    free(cl);
    return 0;
}

int media_recorder_start(void *h, int id)
{
    client_t *cl = h;
    if (!cl || cl->magic != MAGIC) return -1003;
    mock_log("start id=%d state=%d", id, cl->state);
    const char *f = getenv("MOCK_START_RET");
    if (f) return atoi(f);
    if (id != 0 && id != 1 && id != 3) return -1011; /* no such rec id */
    if (cl->state != 1) return -1005;
    if (!cl->external || !cl->path[0]) {
        snprintf(cl->path, sizeof cl->path,
                 "/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_%04d.MP4",
                 cl->next_file++);
    }
    cl->state = 2;
    cl->id_in_use = id;
    cl->state = 3;
    return 0;
}

int media_recorder_stop(void *h, int id)
{
    client_t *cl = h;
    if (!cl || cl->magic != MAGIC) return -1003;
    mock_log("stop id=%d state=%d", id, cl->state);
    const char *f = getenv("MOCK_STOP_RET");
    if (f) return atoi(f);
    if (cl->state == 1) return -1005;
    if (id != 0 && id != 1 && id != 3) return -1011;
    cl->state = 4;
    cl->state = 1;
    cl->id_in_use = 0;
    return 0;
}

static size_t mock_venc_off(void)
{
    const char *env = getenv("MOCK_ABI");
    return (env && !strcmp(env, "g2")) ? 0x4c : 0x50;
}

static size_t mock_path_off(void)
{
    const char *env = getenv("MOCK_ABI");
    return (env && !strcmp(env, "g2")) ? 0x50 : 0x54;
}

int media_recorder_get_param(void *h, rec_param_t *p)
{
    client_t *cl = h;
    if (!cl || cl->magic != MAGIC || !p) return -1003;
    u32 m = p->mask;
    size_t po = mock_path_off();
    size_t vo = mock_venc_off();
    if (m & 0x1) memcpy(&p->body[0x10 - 8], &cl->state, 4);
    if (m & 0x2) memcpy(&p->body[0x08 - 8], &cl->dev, 4);
    if (m & 0x4) memcpy(&p->body[0x0c - 8], &cl->filetype, 4);
    if (m & 0x10) {
        memset((u8 *)p + po, 0, 256);
        snprintf((char *)p + po, 256, "%s", cl->path);
    }
    if (m & 0x20) {
        memcpy(&p->body[0x28 - 8], &cl->w, 4);
        memcpy(&p->body[0x2c - 8], &cl->h, 4);
    }
    if (m & 0x40) {
        memcpy(&p->body[0x30 - 8], &cl->fps_num, 4);
        memcpy(&p->body[0x34 - 8], &cl->fps_den, 4);
    }
    if (m & 0x80) memcpy(&p->body[0x38 - 8], &cl->bitrate, 4);
    if (m & 0x100) memcpy(&p->body[0x3c - 8], &cl->volume, 4);
    if (m & 0x200) memcpy(&p->body[0x40 - 8], &cl->maxdur, 4);
    if (m & 0x400) memcpy((u8 *)p + vo, &cl->venc, 4);
    if (m & 0x800) memcpy(&p->body[0x44 - 8], &cl->vch, 4);
    if (m & 0x1000) memcpy(&p->body[0x48 - 8], &cl->ach, 4);
    mock_log("get id=%d mask=0x%x", p->id, m);
    return 0;
}

int media_recorder_set_param(void *h, rec_param_t *p)
{
    client_t *cl = h;
    if (!cl || cl->magic != MAGIC || !p) return -1003;
    u32 m = p->mask;
    size_t po = mock_path_off();
    if (m & 0x40) {
        memcpy(&cl->fps_num, &p->body[0x30 - 8], 4);
        memcpy(&cl->fps_den, &p->body[0x34 - 8], 4);
        mock_log("set id=%d fps=%u/%u", p->id, cl->fps_num, cl->fps_den);
    }
    if (m & 0x10) {
        const char *s = (char *)p + po;
        size_t len = strnlen(s, 255);
        if (len >= sizeof cl->path) len = sizeof cl->path - 1;
        memcpy(cl->path, s, len);
        cl->path[len] = 0;
        cl->external = 1;
        mock_log("set id=%d path=%s", p->id, cl->path);
    }
    return 0;
}
