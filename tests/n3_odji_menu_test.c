/* Host test for the N3 stock-menu ODJI preload (x86-64, no device). */
#include <stdio.h>
#include <string.h>
#include <assert.h>
#include <stdint.h>

int n3_odji_parse_entry(const char *filename, const char *first_line,
                        char *id_out, int id_cap, char *label_out, int label_cap);
void n3_odji_test_reset(void);
void n3_odji_test_set_newstr(void *f);
int n3_odji_test_build_row(int menu_idx, int row, const char *id,
                           const char *title, const char *sub, const void *tmpl);
const char *n3_odji_test_row_id(int menu_idx, int row);
void *n3_odji_test_item(int menu_idx, int row);
int n3_odji_test_action(int menu_idx, int row);
const char *n3_odji_test_selected(void);
int n3_odji_test_reboots(void);

static unsigned char items[4][256] __attribute__((aligned(8)));
static unsigned char action[64] __attribute__((aligned(8)));

static void *fake_str(const char *s)
{
    return (void *)s;
}

int main(void)
{
    char id[64], label[64];

    assert(n3_odji_parse_entry("alpha-1.sh", "# name: Alpha OS\n",
                               id, sizeof id, label, sizeof label));
    assert(strcmp(id, "alpha-1") == 0);
    assert(strcmp(label, "Alpha OS") == 0);
    assert(n3_odji_parse_entry("plain_name.sh", "#!/system/bin/sh\n",
                               id, sizeof id, label, sizeof label));
    assert(strcmp(id, "plain_name") == 0);
    assert(strcmp(label, "plain_name") == 0);
    const char *const bads[] = {
        "stock.sh", "none.sh", ".hidden.sh", "a..b.sh", "bad name.sh",
        "nosh", "alpha.txt", NULL
    };
    for (const char *const *bp = bads; *bp; bp++)
        assert(!n3_odji_parse_entry(*bp, "", id, sizeof id, label, sizeof label));

    memset(items, 0, sizeof items);
    memset(action, 0, sizeof action);
    ((unsigned long *)items[0])[4] = (unsigned long)action;
    ((unsigned long *)items[0])[5] = 0x1234UL;
    ((unsigned long *)items[0])[10] = 0xaaUL;
    ((unsigned long *)items[0])[11] = 0xbbUL;
    ((unsigned long *)items[0])[12] = 0xccUL;

    n3_odji_test_reset();
    n3_odji_test_set_newstr((void *)fake_str);
    assert(n3_odji_test_build_row(0, 0, "odji", "ODJI", "OS menu", items[0]) == 1);
    assert(n3_odji_test_build_row(0, 1, "stock", "Stock", "Select OS", items[0]) == 1);
    assert(n3_odji_test_build_row(0, 2, "beta", "Beta OS", "Current", items[0]) == 1);
    assert(strcmp(n3_odji_test_row_id(0, 0), "odji") == 0);
    assert(strcmp(n3_odji_test_row_id(0, 1), "stock") == 0);
    assert(strcmp(n3_odji_test_row_id(0, 2), "beta") == 0);

    unsigned long *item = (unsigned long *)n3_odji_test_item(0, 2);
    unsigned long *act = (unsigned long *)item[4];
    assert(item[4] != 0);
    assert(item[5] == 0); /* host test has no EW bitmap factory */
    assert(item[10] == 0 && item[11] == 0 && item[12] == 0);
    assert(item[16] != 0 && item[17] != 0);
    assert(act[4] != 0 && act[5] != 0 && act[6] != 0);

    assert(n3_odji_test_action(0, 2) == 1);
    assert(strcmp(n3_odji_test_selected(), "beta") == 0);
    assert(n3_odji_test_reboots() == 1);
    assert(n3_odji_test_action(0, 1) == 1);
    assert(strcmp(n3_odji_test_selected(), "stock") == 0);
    assert(n3_odji_test_reboots() == 1);

    printf("test_n3_odji_menu: OK (parse + row + selection)\n");
    return 0;
}
