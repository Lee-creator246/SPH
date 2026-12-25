"""出错时留一张截图，方便事后排查。UID 和昵称会涂黑。"""
from __future__ import annotations

import time

import cv2

from sph import pages

from .paths import FAIL

KEEP = 60                       # 最多留几张
UID = (0, 674, 278, 720)
NAME = (0, 125, 560, 195)       # 主菜单左上角的昵称和称号


def keep(page, tag: str):
    """page 是最后看到的画面。留图失败不能影响任务，所以这里不抛异常。"""
    try:
        kind = pages.recognize(page)
        if kind == 'login':             # 登录页带手机号/账号，不留截图
            return None
        image = page.image.copy()
        hide = [UID]
        if kind in ('menu', ''):
            hide.append(NAME)
        # 别人发来的邀请里有昵称，整张中间都涂掉
        if pages.matches(pages.BY_ID['invite'], page):
            hide.append(pages.CENTER)
        for l, t, r, b in hide:
            image[t:b, l:r] = 0
        FAIL.mkdir(parents=True, exist_ok=True)
        for old in sorted(FAIL.glob('*.jpg'))[:-KEEP + 1]:
            old.unlink(missing_ok=True)
        path = FAIL / f'{time.strftime("%Y%m%d-%H%M%S")}-{tag}.jpg'
        ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            path.write_bytes(data.tobytes())
            return path
    except Exception:
        pass
    return None
