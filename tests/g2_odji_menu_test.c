/* Host test for the G2 stock-menu ODJI preload (x86-64, no device). */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

int g2_odji_parse_entry(const char *filename, const char *first_line,
                        char *id_out, int id_cap, char *label_out, int label_cap);
void g2_odji_test_reset(void);
int g2_odji_test_prop_has_line(const char *buf, const char *key, const char *val);
void g2_odji_test_set_entries(const char *const *ids, const char *const *labels, int n);
void g2_odji_test_set_selection(const char *s);
void g2_odji_test_set_newstr(void *f);
int g2_odji_test_prepare(int menu_idx, void *ds, void *self, void *orig_size, void *orig_at);
int g2_odji_test_wrap_size(int menu_idx, void *ds);
void *g2_odji_test_wrap_at(int menu_idx, void *ds, int index);
const char *g2_odji_test_row_id(int menu_idx, int row);
const char *g2_odji_test_row_title(int menu_idx, int row);
const char *g2_odji_test_row_sub(int menu_idx, int row);
void *g2_odji_test_item(int menu_idx, int row);
int g2_odji_test_action(int menu_idx, int row);
const char *g2_odji_test_selected(void);
int g2_odji_test_reboots(void);

static unsigned char items[4][256] __attribute__((aligned(8)));
static unsigned char action[64] __attribute__((aligned(8)));
static int fake_stock_size = 4;

static void *fake_str(const char *s)
{
    return (void *)s;
}

static int fake_size(void *d)
{
    (void)d;
    return fake_stock_size;
}

static void *fake_at(void *d, int i)
{
    (void)d;
    return (i >= 0 && i < fake_stock_size) ? items[i] : NULL;
}

int main(void)
{
    char id[64], label[64];

    assert(g2_odji_test_prop_has_line(
        "ro.product.device=e3t_zv900\nro.build.version.incremental=19109\n",
        "ro.build.version.incremental", "19109"));
    assert(!g2_odji_test_prop_has_line(
        "ro.product.device=e3t_zv900\nro.build.version.incremental=191090\n",
        "ro.build.version.incremental", "19109"));
    assert(!g2_odji_test_prop_has_line(
        "ro.product.device=e3t_zv300\nro.build.version.incremental=19109\n",
        "ro.product.device", "e3t_zv900"));

    assert(g2_odji_parse_entry("alpha-1.sh", "# name: Alpha OS\n",
                               id, sizeof id, label, sizeof label));
    assert(strcmp(id, "alpha-1") == 0);
    assert(strcmp(label, "Alpha OS") == 0);
    assert(g2_odji_parse_entry("plain_name.sh", "#!/system/bin/sh\n",
                               id, sizeof id, label, sizeof label));
    assert(strcmp(id, "plain_name") == 0);
    assert(strcmp(label, "plain_name") == 0);
    const char *const bads[] = {
        "stock.sh", "none.sh", ".hidden.sh", "a..b.sh", "bad name.sh",
        "nosh", "alpha.txt", NULL
    };
    for (const char *const *bp = bads; *bp; bp++)
        assert(!g2_odji_parse_entry(*bp, "", id, sizeof id, label, sizeof label));

    memset(items, 0, sizeof items);
    memset(action, 0, sizeof action);
    ((unsigned long *)items[0])[4] = (unsigned long)action;
    ((unsigned long *)items[0])[5] = 0x1234UL;
    ((unsigned long *)items[0])[16] = 0xaaaaUL;
    ((unsigned long *)items[0])[17] = 0xbbbbUL;

    g2_odji_test_reset();
    g2_odji_test_set_newstr((void *)fake_str);
    g2_odji_test_set_selection("beta");
    {
        const char *ids[] = {"alpha", "beta"};
        const char *labels[] = {"Alpha OS", "Beta OS"};
        g2_odji_test_set_entries(ids, labels, 2);
    }
    assert(g2_odji_test_prepare(0, (void *)0x1000, (void *)0x2000,
                                (void *)fake_size, (void *)fake_at) == 1);
    assert(g2_odji_test_wrap_size(0, (void *)0x1000) == 7);
    assert(g2_odji_test_wrap_at(0, (void *)0x1000, 0) == g2_odji_test_item(0, 0));
    assert(g2_odji_test_wrap_at(0, (void *)0x1000, 6) == items[3]);

    assert(strcmp(g2_odji_test_row_id(0, 0), "stock") == 0);
    assert(strcmp(g2_odji_test_row_title(0, 0), "ODJI: Stock") == 0);
    assert(strcmp(g2_odji_test_row_sub(0, 0), "Select OS") == 0);
    int beta_row = -1;
    for (int r = 1; r < 3; r++) {
        if (strcmp(g2_odji_test_row_id(0, r), "beta") == 0) {
            beta_row = r;
            assert(strcmp(g2_odji_test_row_title(0, r), "ODJI: Beta OS") == 0);
            assert(strcmp(g2_odji_test_row_sub(0, r), "Current") == 0);
        }
    }
    assert(beta_row > 0);
    unsigned long *item = (unsigned long *)g2_odji_test_item(0, beta_row);
    unsigned long *act = (unsigned long *)item[4];
    assert(item[5] == 0x1234UL);
    assert(item[16] != 0 && item[17] != 0);
    assert(act[4] != 0 && act[5] != 0);

    assert(g2_odji_test_action(0, beta_row) == 1);
    assert(strcmp(g2_odji_test_selected(), "beta") == 0);
    assert(g2_odji_test_reboots() == 1);
    assert(g2_odji_test_action(0, 0) == 1);
    assert(strcmp(g2_odji_test_selected(), "stock") == 0);
    assert(g2_odji_test_reboots() == 1);

    printf("test_g2_odji_menu: OK (prop gate + parse + wrapper + selection)\n");
    return 0;
}
