"""knobmenu: the channel knob scrolls menus/pick lists as Down (clockwise) / Up (counter-clockwise).
Screens 0x0D (menu), 0x0F (quick list picker), 0x1C only; everything else sees the stock knob keys."""

NAME = "knobmenu"
VERSION = 1
RAM = 0
SOURCES = ["knobmenu.c"]
HOOKS = [
    dict(site=0x0807C416, orig="acf79bfd", asm="bl {knob_post}",
         why="encoder_poll -> key_post_wait, counter-clockwise (key_post_code = 0x12)"),
    dict(site=0x0807C42E, orig="acf78ffd", asm="bl {knob_post}",
         why="encoder_poll -> key_post_wait, clockwise (key_post_code = 0x11)"),
]


def test(e, m, fw):
    posted = []
    e.stub(fw["key_post_wait"], lambda e: posted.append(e.r8(fw["key_post_code"])))
    pend11, pend12 = fw["encoder_pending_key11"], fw["encoder_pending_key12"]

    def turn(screen, cw):
        posted.clear()
        e.w8(fw["screen_id"], screen)
        for a, v in (("key_press_state", 0), ("key_post_code", 0), ("key_code", 0)):
            e.w8(fw[a], v)
        e.w8(pend11, 1 if cw else 0)
        e.w8(pend12, 0 if cw else 1)
        e.call(fw["encoder_poll"])          # the real stock function, through both hook sites
        assert e.r8(pend11) == 0 and e.r8(pend12) == 0
        assert len(posted) == 1, posted
        return posted[0]

    for scr in (0x0D, 0x0F, 0x1C):
        assert turn(scr, True) == 0x10, "screen %#x cw" % scr
        assert turn(scr, False) == 0x0F, "screen %#x ccw" % scr
    for scr in (0x00, 0x09, 0x0C, 0x0E, 0x22):
        assert turn(scr, True) == 0x11, "screen %#x cw must stay stock" % scr
        assert turn(scr, False) == 0x12, "screen %#x ccw must stay stock" % scr
    return "menu screens 0x0D/0x0F/0x1C: cw->Down, ccw->Up; standby/0x09/0x0C/0x0E/scope unchanged"
