#include <stdio.h>
#include <alsa/asoundlib.h>
#include <libudev.h>
#include <zlib.h>
#include <expat.h>
#include <xkbcommon/xkbcommon.h>
int main(void) {
    struct udev *u = udev_new();
    struct xkb_context *x = xkb_context_new(XKB_CONTEXT_NO_ENVIRONMENT_NAMES);
    if (!u || !x) return 2;
    struct xkb_keymap *map = xkb_keymap_new_from_names(x, NULL, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!map) return 3;
    xkb_keymap_unref(map);
    printf("ALSA %s, %s, zlib %s, udev+xkb ok\n", snd_asoundlib_version(), XML_ExpatVersion(), zlibVersion());
    udev_unref(u);
    xkb_context_unref(x);
    return 0;
}
