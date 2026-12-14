"""进驻总览只用同一岗位的头像区分可能显示为同一短名的干员。"""

from pathlib import Path

import cv2
import numpy as np

from arknights_mower import __rootdir__
from arknights_mower.utils.image import loadimg
from arknights_mower.utils.resource_pkg import resource_ui_path

LONG_NAME_WIDTH = 130
AVATAR_DIR = "avatar/overview"
PATCH_HEIGHT, PATCH_WIDTH = 70, 86


def longer_names(name, templates):
    """按选人页姓名模板的实际宽度判断哪些长名会滚动。"""
    return {
        other
        for other, template in templates.items()
        if name != other
        and name in other
        and cv2.boundingRect(template)[2] >= LONG_NAME_WIDTH
    }


def avatar_patch(gray):
    # 避开边框、心情图标和工作状态文字。
    return cv2.resize(gray, (150, 150))[25:95, 32:118]


def avatar_name(img, y, index, candidates):
    directory = resource_ui_path(AVATAR_DIR)
    if directory is None:
        ui = Path(__rootdir__).parent / "ui"
        directory = (
            ui / ("public" if (ui / "public/avatar").is_dir() else "dist") / AVATAR_DIR
        )
    x = 946 + 168 * index
    slot = cv2.cvtColor(img[y + 44 : y + 122, x + 26 : x + 124], cv2.COLOR_RGB2GRAY)
    if np.ptp(slot) == 0:
        return None
    scores = []
    for name in candidates:
        try:
            patches = loadimg(str(directory / f"{name}.webp"), gray=True)
        except (OSError, cv2.error, ValueError):
            return None
        if (
            patches is None
            or patches.shape[1] != PATCH_WIDTH
            or len(patches) % PATCH_HEIGHT
        ):
            return None
        # 同一干员的精二和时装只取最高分，分差在不同干员之间计算。
        best = 0
        for patch in patches.reshape(-1, PATCH_HEIGHT, PATCH_WIDTH):
            if np.ptp(patch) == 0:
                return None
            score = cv2.matchTemplate(slot, patch, cv2.TM_CCOEFF_NORMED).max()
            best = max(best, score)
        scores.append((best, name))
    scores.sort(reverse=True)
    score, name = scores[0]
    return name if score >= 0.84 and score - scores[1][0] >= 0.10 else None
