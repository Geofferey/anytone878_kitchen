"""tnc: KISS TNC on the USB serial port (main menu "TNC Mode"), AFSK1200, full AX.25 (APRS, BBS).
Includes aprs_rx (same demod and hooks, so either/or with aprs_rx and capture). Exit from USB: C0 06 'EXIT' C0."""
import importlib.util
import struct
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("mod_aprs_rx_for_tnc", Path(__file__).resolve().parents[1] / "aprs_rx/mod.py")
APRS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(APRS)

NAME = "tnc"
VERSION = 1
RAM = 2624
SOURCES = ["tnc.c"]
HOOKS = APRS.HOOKS + [
    dict(site=0x08081158, orig="17f054f9", asm="bl {tnc_rx_arm}",
         why="usb_pc_link_step -> usb_cdc_rx_arm: in TNC mode consume the packet as KISS, re-arm when there's room"),
    dict(site=0x080813E4, orig="fff722ff", asm="bl {tnc_p3}",
         why="task_p3 loop -> radio_quiesce_for_pc (every 10 ms): KISS output, CSMA + TX state machine"),
    dict(site=0x0806ED56, orig="fff787fb", asm="bl {tnc_prepare}",
         why="aprs_tx_frame_prepare -> aprs_build_tx_frame: our KISS frame instead of the stock one when keyed"),
    dict(site=0x080452A8, orig="fff73eff", asm="bl {tnc_menu_count}",
         why="menu_L1_show -> menu_top_hide_count: one more main-menu row, 'TNC Mode: Off/On'"),
    dict(site=0x08045A50, orig="fff796f8", asm="bl {tnc_menu_enter}",
         why="menu_L1_enter -> menu_goto_node(7, 1): Enter on our row toggles TNC mode"),
    dict(site=0x08038C0A, orig="fcf76cf9", asm="bl {tnc_icon}",
         why="menu renderer, top menu, selected row -> menu_icon_row: our icon on our row"),
    dict(site=0x08038C34, orig="fcf757f9", asm="bl {tnc_icon}",
         why="menu renderer, top menu, unselected row -> menu_icon_row"),
    dict(site=0x0803F8D8, orig="eff747fa", asm="bl {tnc_status_bar}",
         why="paint_standby -> status_bar_paint: red TNC in the status row while on"),
]
ICON = ["................", "...c.......c....", "..c..c.a.c..c...", ".c..c..a..c..c..",
        ".c..c..a..c..c..", ".c..c..a..c..c..", "..c..c.a.c..c...", "...c...a...c....",
        ".......a........", ".LLLLLLLLLLLLLL.", ".LDDDDDDDDDDDDL.", ".LDgDyDrDDkkkDL.",
        ".LDDDDDDDDDDDDL.", ".LLLLLLLLLLLLLL.", "..LL........LL..", "................"]   # = tnc.c ICON
ICON_PAL = dict(c=0x4F7A, a=0xE71C, L=0xAD55, D=0x2945, g=0x07E0, y=0xFFE0, r=0xF800, k=0x8410)

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import afsk1200 as A  # noqa: E402

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
BIT = 0x20000E70                     # afsk_next_bit's output bit
HANDLE = 0x2000D9A8


def kiss(cmd, body):
    out = bytearray([FEND, cmd])
    for b in body:
        out += bytes([FESC, TFEND]) if b == FEND else bytes([FESC, TFESC]) if b == FESC else bytes([b])
    return bytes(out + bytes([FEND]))


def unkiss(stream):
    frames, cur, esc = [], None, False
    for b in stream:
        if b == FEND:
            if cur:
                frames.append(bytes(cur))
            cur, esc = bytearray(), False
        elif cur is None:
            continue
        elif b == FESC:
            esc = True
        else:
            cur.append({TFEND: FEND, TFESC: FESC}.get(b, b) if esc else b)
            esc = False
    return frames


def hdlc(bits):
    """Data bits (bit-stuffed, flags unstuffed) -> frames incl. FCS."""
    out, reg, cur, ones, byte, n = [], 0, None, 0, 0, 0
    for b in bits:
        reg = ((reg << 1) | b) & 0xFF
        if reg == 0x7E:
            if cur and n == 7:
                out.append(bytes(cur))
            cur, ones, byte, n = bytearray(), 0, 0, 0
            continue
        if cur is None:
            continue
        if b:
            ones += 1
            if ones > 6:
                cur = None
                continue
        else:
            if ones == 5:
                ones = 0
                continue
            ones = 0
        byte |= b << n
        n += 1
        if n == 8:
            cur.append(byte)
            byte, n = 0, 0
    return out


def test(e, m, fw):
    r = APRS.test(e, m, fw)                      # TNC off: exactly aprs_rx (also initialises the demod slice)
    s = m["syms"]
    posts, events, gotos, arms, sent = [], [], [], [], []
    e.stub(fw["rf_cmd_post"], lambda e: posts.append(e.arg(0)))
    e.stub(fw["app_event_post"], lambda e: events.append(e.arg(0)))
    e.stub(fw["menu_goto_node"], lambda e: gotos.append((e.arg(0), e.arg(1))))
    e.stub(fw["usb_cdc_rx_arm"], lambda e: arms.append(e.arg(0)))
    e.stub(fw["usb_ep_tx_start"], lambda e: sent.append(e.read(e.arg(2), e.arg(3))) or e.w8(fw["usb_tx_done"], 1))
    e.stub(fw["radio_quiesce_for_pc"], lambda e: None)
    bt = [0]
    e.stub(fw["bt_board_present"], lambda e: bt[0])
    REC = 0x20010000
    RS = fw["radio_settings"]
    saves = []
    e.stub(fw["settings_save_nand"], lambda e: saves.append("settings"))
    e.stub(fw["chan_rec_save_current"], lambda e: saves.append("chan"))
    e.stub(fw["sides_reload_freqs"], lambda e: None)
    e.stub(fw["chan_apply"], lambda e: None)
    tn = lambda: m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1")
    lbl = lambda i: e.read(e.r32(e.r32(fw["list_items"]) + 4 * i), 16).split(b"\0")[0]

    # --- menu: the real hide count / vis->ID map, analog/digital, with/without BT board
    ITEMS = 0x20011000
    for i in range(12):
        e.write(0x20011100 + 16 * i, b"item%d\0" % i)
        e.w32(ITEMS + 4 * i, 0x20011100 + 16 * i)
    e.w32(fw["cur_chan_rec"], REC)
    for digital in (0, 1):
        for bt[0] in (0, 1):
            e.w8(REC + 8, digital)
            e.w32(fw["list_items"], ITEMS)
            c = e.call(s["tnc_menu_count"], 12)
            stock = e.call(fw["menu_top_hide_count"], 12)
            assert c == stock + 1, (digital, bt[0], c, stock)
            assert e.call(fw["menu_top_vis_to_id"], c - 1) == 12
            assert lbl(e.call(fw["menu_top_vis_to_id"], c - 1)) == b"TNC Mode: Off"
            assert [lbl(e.call(fw["menu_top_vis_to_id"], v)) for v in range(stock)] == \
                [b"item%d" % e.call(fw["menu_top_vis_to_id"], v) for v in range(stock)]
    e.w8(REC + 8, 0)
    e.w8(REC + 0x21, 0)                           # APRS Receive off: only TNC mode starts the demod
    e.w32(fw["list_count"], c)
    e.w32(fw["list_cursor"], 2)
    e.call(s["tnc_menu_enter"], 7, 1)
    assert gotos == [(7, 1)] and not posts, "other rows: stock goto"
    # boot with no saved TNC mode: nothing happens
    e.w8(RS + 0x54, 0)
    e.w8(RS + 0x2D, 1)                            # dual watch on
    e.w8(REC + 8, 0x5D)                           # main channel digital (DMR VFO)
    for _ in range(101):
        e.call(s["tnc_p3"])
    assert not saves and not posts and e.r8(tn() + 4) == 0, "boot without TNC mode"
    e.w32(fw["list_cursor"], c - 1)
    e.call(s["tnc_menu_enter"], 7, 1)
    assert gotos == [(7, 1)] and lbl(12) == b"TNC Mode: On", "our row toggles (label at once)"
    e.call(s["tnc_p3"])                           # p3 applies it
    assert e.r8(tn() + 4) == 1 and posts == [1] and events
    assert e.r8(RS + 0x2D) == 0 and e.r8(REC + 8) == 0x5C, "dual watch off, channel analog"
    assert e.r8(RS + 0x54) == 0x8F and e.r8(RS + 0x55) == 1 and saves == ["settings"], "originals saved"

    # --- RX: demod on a non-APRS analog channel; frames to the host as KISS (incl. one too long for stock)
    e.w8(fw["tim6_audio_mode"], 0)
    e.call(s["aprs_sigdec"])
    assert e.r8(fw["tim6_audio_mode"]) == 5, "TNC mode must start the demod on any analog channel"
    e.w8(fw["usb_dev_state"], 3)
    e.w8(fw["usb_tx_done"], 1)
    f1 = A.ax25_ui("N0CALL-1", "BBS", [], b"esc \xc0 fend \xdb fesc")
    f2 = A.ax25_ui("N0CALL-2", "BBS", ["WIDE1-1"], bytes(range(256)) + b"x" * 30)       # 300+ bytes
    audio = [0.0] * 960
    for f in (f1, f2):
        audio += A.modulate(f, 9600, amp=0.45, noise=0.03) + [0.0] * 1500
    for i, v in enumerate(audio):
        e.w16(fw["adc_pc0_rx_audio"], min(255, max(0, int(128 + 120 * v))) << 4)
        e.run_from(0x08004A4C, regs=dict(r0=5), stack=(0x4444, 0x08000101))
        if i % 96 == 95:
            e.call(s["aprs_p14"])
            e.call(s["tnc_p3"])
    for _ in range(20):
        e.call(s["tnc_p3"])
    assert all(len(p) <= 63 for p in sent), "IN packets must stay below 64 (no ZLP)"
    got = unkiss(b"".join(sent))
    assert got == [b"\0" + f1[:-2], b"\0" + f2[:-2]], [g[:20] for g in got]

    # --- TX: KISS in over two packets + params, CSMA, the stock prepare + bit pump put it on air
    e.w8(fw["ana_sq_open"], 0)
    e.w8(fw["rf_tx_active"], 0)
    e.w8(fw["sig_seq_state"], 0)
    e.w32(fw["tx_freq_10hz"], 43000000)            # RF parked on the sub side (dual watch): must not matter
    e.w32(fw["tx_freq_a"], 14439000)
    e.w32(fw["rx_freq_a"], 14439000)
    e.w32(fw["aprs_tx_freq_10hz"], 14480000)
    e.w8(fw["aprs_preamble_flags"], 0x3C)
    t1 = A.ax25_ui("N0CALL", "APRS", [], b"hello \xc0\xdb world")[:-2]
    t2 = A.ax25_ui("N0CALL", "CQ", ["WIDE2-2"], b"second frame " * 15)[:-2]
    stream = kiss(0x02, b"\xff") + kiss(0x01, b"\x1e") + kiss(0x00, t1) + kiss(0x00, t2)
    pk = [stream[i:i + 64] for i in range(0, len(stream), 64)]
    posts.clear()

    def out_packet(p):
        e.write(fw["pc_buf"], p)
        e.w32(fw["usb_rx_pending_len"], len(p))
        arms.clear()
        e.call(s["tnc_rx_arm"], HANDLE)
        assert e.r32(fw["usb_rx_pending_len"]) == 0, "stock must not dispatch the packet"
        return bool(arms)
    i, armed, aired = 0, True, []
    for _ in range(60):
        if armed and i < len(pk):                   # host -> radio: a packet only lands once the EP is armed
            armed = out_packet(pk[i])
            i += 1
        elif not armed:
            arms.clear()                            # usb_rx_done still 1: stock calls the arm hook each loop
            e.call(s["tnc_rx_arm"], HANDLE)
            armed = bool(arms)
        e.w8(fw["ana_sq_open"], 1)                  # busy channel: never keys
        e.call(s["tnc_p3"])
        assert 0x16 not in posts
        e.w8(fw["ana_sq_open"], 0)
        e.call(s["tnc_p3"])
        if 0x16 in posts:
            posts.clear()
            assert e.r32(fw["aprs_tx_freq_10hz"]) == 14439000, "TX on the channel frequency"
            assert e.r8(fw["aprs_preamble_flags"]) == 45, "TXDELAY 30 -> 45 flags"
            assert e.r8(fw["aprs_tx_restore_after"]) == 1
            e.w8(fw["sig_seq_state"], 14)
            e.call(fw["aprs_tx_frame_prepare"])     # rf task: the stock function with our hook inside
            e.call(fw["afsk_state_reset"])
            bits = []
            for _ in range(20000):
                if e.r8(fw["afsk_tx_done"]):
                    break
                e.call(fw["afsk_next_bit"])        # DMA1_Channel7_IRQHandler's pair: bit, then NRZI/stuff-count reset
                bits.append(e.r8(BIT))
                e.call(fw["afsk_bit_advance"])
            aired += hdlc(bits)
            e.w8(fw["sig_seq_state"], 0)
            e.call(s["tnc_p3"])
            assert e.r32(fw["aprs_tx_freq_10hz"]) == 14480000 and e.r8(fw["aprs_preamble_flags"]) == 0x3C, "restored"
        if len(aired) == 2:
            break
    want = [t + struct.pack("<H", A.crc16_x25(t)) for t in (t1, t2)]
    assert aired == want, [a[:24] for a in aired]

    # --- main side with a repeater offset: frame dropped, never keyed
    drops = e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68)
    e.w32(fw["tx_freq_a"], 14939000)
    posts.clear()
    assert out_packet(kiss(0x00, t1))
    for _ in range(5):
        e.call(s["tnc_p3"])
    assert 0x16 not in posts, "keyed with TX != RX"
    assert e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68) == drops + 1
    e.w32(fw["tx_freq_a"], 14439000)

    # --- TX Prohibit (record +9 [6:5]): never key, whatever else is in order. Both non-zero
    # encodings, because the field is two bits and only "Off" may transmit.
    for bits in (0x20, 0x40, 0x60):
        drops = e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68)
        e.w8(REC + 9, bits)
        posts.clear()
        assert out_packet(kiss(0x00, t1))
        for _ in range(5):
            e.call(s["tnc_p3"])
        assert 0x16 not in posts, "keyed on a TX Prohibit channel (+9 = %#02x)" % bits
        assert e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68) == drops + 1
    e.w8(REC + 9, 0)                              # Off again: and now it must key
    posts.clear()
    assert out_packet(kiss(0x00, t1))
    for _ in range(40):
        e.call(s["tnc_p3"])
        if 0x16 in posts:
            break
    assert 0x16 in posts, "TX Prohibit Off must still transmit"
    e.w8(tn() + 5, 0)                             # back to T_IDLE for the checks that follow
    e.w8(fw["sig_seq_state"], 0)
    posts.clear()

    # --- USB recovery: the endpoint comes back without tnc_rx_arm ever being called again.
    # This is the RF-into-the-USB case. The arm is deliberately withheld while a frame waits, and
    # the only thing that pays it back is another call to the hook -- so if the hook stops being
    # called the host NAKs for ever. p3 has to be able to recover on its own.
    T_SENDING, TSTATE = 3, 5                       # tstate is at +5 (tools/kiss.py reads it there)
    # usb_watchdog arms with the real symbol, so the expected handle is this model's address --
    # not the module-level HANDLE, which is a UV constant the other calls merely pass through.
    H = fw["usb_cdc_handle"]
    e.w8(fw["usb_dev_state"], 3)
    e.call(s["tnc_p3"])
    st = tn()
    # (a) link drops and returns: half-received frame discarded, endpoint armed exactly once
    e.w8(st + TSTATE, T_SENDING)                   # drain() refuses while TX is in flight
    assert not out_packet(kiss(0x00, t1)), "a frame that cannot drain must withhold the arm"
    arms.clear()
    e.w8(fw["usb_dev_state"], 0)                   # RF glitch: device unconfigured
    e.call(s["tnc_p3"])
    assert not arms, "nothing to arm while the link is down"
    e.w8(fw["usb_dev_state"], 3)                   # re-enumerated
    e.call(s["tnc_p3"])
    assert arms == [H], "p3 must re-arm the endpoint after the link returns, got %r" % (arms,)
    arms.clear()
    e.call(s["tnc_p3"])
    assert not arms, "and must not arm twice"
    # (b) pending bytes that never drain are dropped after RLEN_STALL loops, then armed
    e.w8(st + TSTATE, T_SENDING)
    assert not out_packet(kiss(0x00, t1)), "withheld again"
    arms.clear()
    for _ in range(199):
        e.call(s["tnc_p3"])
    assert not arms, "must not give up before the stall timeout"
    for _ in range(3):
        e.call(s["tnc_p3"])
    assert arms == [H], "stalled OUT bytes must be dropped and the endpoint armed, got %r" % (arms,)
    e.w8(st + TSTATE, 0)
    e.w8(fw["usb_dev_state"], 3)
    arms.clear()

    # --- KISS SetHardware "FREQ": retune from the host, with every guard checked
    # Only freq_10hz_to_bcd is stubbed here. sides_reload_freqs, chan_apply and app_event_post
    # already are, further up, and modemu's stub() adds a unicorn hook every call without removing
    # the previous one -- so re-stubbing an address makes its callback fire twice. Watch e.calls
    # for those instead, and reuse the existing events list.
    bcd = []
    e.stub(fw["freq_10hz_to_bcd"], lambda e: bcd.append((e.arg(0), e.arg(1))))
    st = tn()
    seen = lambda a: e.calls.count(a & ~1)
    e.w8(RS + 0x2C, 0)                      # main = side A
    e.w8(RS + 0x15, 1)                      # side A in VFO mode
    e.w8(fw["rf_tx_active"], 0)
    e.w8(st + 5, 0)                         # T_IDLE
    e.w32(REC + 4, 0x12345678)              # a repeater offset to be cleared

    def hw(payload):
        bcd.clear(); events.clear()
        before = (seen(fw["sides_reload_freqs"]), seen(fw["chan_apply"]))
        r = out_packet(kiss(0x06, payload.encode()))
        hw.ran = (seen(fw["sides_reload_freqs"]) > before[0], seen(fw["chan_apply"]) > before[1])
        return r

    hw("FREQ14439000")
    assert bcd and bcd[0][0] == 14439000, "must convert the decimal 10 Hz value: %r" % (bcd,)
    assert bcd[0][1] == REC, "BCD must land at the record's RX frequency"
    assert e.r32(REC + 4) == 0, "the offset must be zeroed, so TX == RX"
    assert hw.ran == (True, True), "stock retune path must run, got %r" % (hw.ran,)
    assert events and set(events) == {0x7FFFFFFF}, "app_event_post got %r" % (events,)

    # refused: a memory channel (editing it would mean touching the codeplug)
    e.w8(RS + 0x15, 0)
    e.w32(REC + 4, 0x11223344)
    hw("FREQ14439000")
    assert not bcd and hw.ran == (False, False), "a memory channel must be refused"
    assert e.r32(REC + 4) == 0x11223344, "and the record must be left untouched"
    e.w8(RS + 0x15, 1)

    # refused: while transmitting, and while the TX machine is busy
    for setup in (lambda: e.w8(fw["rf_tx_active"], 1), lambda: e.w8(st + 5, 3)):
        setup()
        hw("FREQ14439000")
        assert not bcd, "must refuse while transmitting or mid-TX"
        e.w8(fw["rf_tx_active"], 0)
        e.w8(st + 5, 0)

    # refused: malformed, empty, too long, and out of the sane range
    for bad in ("FREQ", "FREQ1443900x", "FREQ1234567890", "FREQ9000000", "FREQ70000000"):
        hw(bad)
        assert not bcd and hw.ran == (False, False), "must refuse %r" % bad

    # accepted again afterwards, so a refusal leaves no sticky state
    hw("FREQ43000000")
    assert bcd and bcd[0][0] == 43000000, "must still accept a good command after refusals"
    assert hw.ran == (True, True)
    e.w32(REC + 4, 0)

    # --- menu icon: stock draw first, then our 16x16 over our row's slot (both backgrounds); others untouched
    import modemu
    from unicorn.arm_const import UC_ARM_REG_SP
    lcd, row = [], []
    e.stub(fw["menu_icon_row"], lambda e: row.append(e.r32(e.u.reg_read(UC_ARM_REG_SP) + 8)) or 7)
    e.stub(fw["lcd_bus_put_byte"], lambda e: lcd.append(e.arg(0) & 0xFF))
    for f in ("GPIO_SetBits", "GPIO_ResetBits", "lcd_set_window", "lcd_write_cmd"):
        e.stub(fw[f], lambda e: None)

    def icon(addr):                               # 7 args: r0-r3 + 3 on the stack at entry SP
        lcd.clear(); row.clear()
        e.write(modemu.SP, struct.pack("<3I", 5, 30, addr))
        assert e.call(s["tnc_icon"], 5, 27, 0x10, 0x16) == 7 and row == [addr]
        return bytes(lcd)
    e.call(s["tnc_menu_count"], 12)
    for shift in (0, 1):
        e.w8(fw["menu_icon_shift"], shift)
        for sel, bg in ((0, 0x0000), (0x2000, 0x0254)):
            got = icon(0x1A0000 + sel + 0x200 * (11 + shift))
            want = b"".join(struct.pack(">H", ICON_PAL.get(ICON[y][x], bg)) for x in range(16) for y in range(16))
            assert got == want, "icon pixels (shift %d, sel %#x)" % (shift, sel)
        assert icon(0x1A0000 + 0x200 * (10 + shift)) == b"", "APRS icon must stay stock"
    e.w32(fw["list_items"], 0x080A23D0)
    assert icon(0x1A0000 + 0x200 * 11) == b"", "other menus' lists: untouched"
    e.call(s["tnc_menu_count"], 12)

    # --- EXIT leaves TNC mode; off = stock arm, packet left for the stock link
    posts.clear(); saves.clear()
    assert out_packet(kiss(0x06, b"EXIT"))
    assert posts == [1] and e.call(s["tnc_menu_count"], 12) and lbl(12) == b"TNC Mode: Off"
    assert e.r8(RS + 0x2D) == 1 and e.r8(REC + 8) == 0x5D and e.r8(RS + 0x54) == 0, "originals back"
    assert saves == ["settings", "chan"]

    # --- power cycle in TNC mode: comes back on, channel (reloaded with its own mode) made analog again
    e.w8(tn() + 17, 2)                            # kiss.py on: request
    e.call(s["tnc_p3"])
    assert e.r8(tn() + 4) == 1 and e.r8(RS + 0x54) == 0x8F
    e.w32(fw["OSTime"], 5000)
    e.call(s["tnc_p3"])
    e.w32(fw["OSTime"], 3)                        # warm reset: RAM state survives, OSTime restarts
    e.w8(REC + 8, 0x5D)
    saves.clear()
    for _ in range(100):
        e.call(s["tnc_p3"])
    assert e.r8(tn() + 4) == 0, "warm reset: off until the boot sync"
    e.call(s["tnc_p3"]); e.call(s["tnc_p3"])     # the step that saw the reset restarts the 100-loop delay
    assert e.r8(tn() + 4) == 1 and e.r8(REC + 8) == 0x5C and not saves, "warm reset: restored"
    e.w32(tn(), 0)                                # power cycle: RAM state gone, settings page reloaded as saved
    e.w8(REC + 8, 0x5D)
    saves.clear()
    for _ in range(100):
        e.call(s["tnc_p3"])
    t = tn()
    assert e.r8(t + 4) == 0
    e.call(s["tnc_p3"])
    assert e.r8(t + 4) == 1 and e.r8(REC + 8) == 0x5C and e.r8(RS + 0x2D) == 0 and not saves, "restored at boot"
    e.w8(REC + 1, 0x77)                           # user switched channel meanwhile: don't touch it on exit
    e.w8(REC + 8, 0x5C)
    e.w8(t + 17, 1)
    e.call(s["tnc_p3"])
    assert e.r8(t + 4) == 0 and e.r8(REC + 8) == 0x5C and e.r8(RS + 0x2D) == 1 and saves == ["settings"]

    # --- status row: red TNC while on, erased once after
    drawn, fills = [], []
    e.stub(fw["status_bar_paint"], lambda e: None)
    e.stub(fw["lcd_draw_text"], lambda e: drawn.append((e.arg(0), e.read(e.r32(e.u.reg_read(UC_ARM_REG_SP) + 4), 4), e.r16(fw["ui_fg_color"]))))
    e.stub(fw["lcd_fill_rect_rounded"], lambda e: fills.append((e.arg(0), e.arg(2))))
    e.w8(fw["screen_id"], 0)
    e.w16(fw["ui_fg_color"], 0xFFFF)
    e.call(s["tnc_status_bar"])
    assert not drawn and not fills, "off: nothing"
    e.w8(t + 4, 1)
    e.call(s["tnc_status_bar"]); e.call(s["tnc_status_bar"])
    assert drawn == [(0x58, b"TNC\0", 0xF800)] * 2 and e.r16(fw["ui_fg_color"]) == 0xFFFF
    e.w8(t + 4, 0)
    e.call(s["tnc_status_bar"]); e.call(s["tnc_status_bar"])
    assert fills == [(0x58, 0x6F)], fills
    e.write(fw["pc_buf"], b"\xd0d\x04\0")
    e.w32(fw["usb_rx_pending_len"], 8)
    arms.clear()
    e.call(s["tnc_rx_arm"], HANDLE)
    assert arms == [HANDLE] and e.r32(fw["usb_rx_pending_len"]) == 8, "TNC off: stock link untouched"
    return r + "; TNC: menu row on the real vis->ID map (ana/dig, BT), RX->KISS (escapes, 300 B frame), " \
        "KISS->CSMA->stock prepare+bit pump->HDLC == frame+FCS (2 packets, TXDELAY), freq/preamble restored, offset refused, TX Prohibit refused (all three non-zero encodings) and Off still transmits, icon, EXIT, FREQ retunes via the stock path and is refused on a memory channel, during TX, malformed or out of range; " \
        "USB recovery: p3 re-arms the OUT endpoint after a link drop and after stalled OUT bytes, never twice; " \
        "mode: dual watch/digital off and back, persisted, restored at boot, status row"
