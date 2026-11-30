/* knobmenu: the channel knob scrolls menus and pick lists like Up/Down.
 *
 * encoder_poll (p14) stores 0x11 (clockwise) / 0x12 (counter-clockwise) in key_post_code and calls
 * key_post_wait. ui_key_handler ignores 0x11/0x12 on the screens below but handles Up/Down (0x0F/0x10)
 * there, so on those screens the code is rewritten before the post. Every other screen (standby
 * channel/VFO stepping, screen 0x0C, the scope mod's 0x22 cursor) gets the knob code unchanged. */
#include "fw.h"

#define KEY_UP     0x0F
#define KEY_DOWN   0x10
#define KNOB_CW    0x11

void knob_post(void)
{
    uint8_t s = screen_id;
    /* 0x0D menu (menu_key_updown), 0x0F quick list picker, 0x1C (Up/Down -> FUN_0804bb72) */
    if (s == 0x0D || s == 0x0F || s == 0x1C)
        key_post_code = key_post_code == KNOB_CW ? KEY_DOWN : KEY_UP;
    key_post_wait();
}
