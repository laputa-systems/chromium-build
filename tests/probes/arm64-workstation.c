#include <stdio.h>
#include <alsa/asoundlib.h>
#include <libudev.h>
#include <zlib.h>
#include <expat.h>
#include <xkbcommon/xkbcommon.h>
int main(void) {
    struct udev *u = udev_new();
    struct xkb_context *x = xkb_context_new(XKB_CONTEXT_NO_DEFAULT_INCLUDES);
    if (!u || !x) return 2;
    printf("ALSA %s, %s, zlib %s, udev+xkb ok\n", snd_asoundlib_version(), XML_ExpatVersion(), zlibVersion());
    udev_unref(u);
    xkb_context_unref(x);
    return 0;
}
