"""信用商店场景只转换倒计时命中后需要判断色相的一个像素。"""

from pathlib import Path

import cv2
import numpy as np

from arknights_mower.utils import recognize
from arknights_mower.utils.scene import Scene


def test_credit_shop_converts_only_the_observed_pixel(monkeypatch):
    frame = (
        Path(__file__).parent / "fixtures/credit_shop/shop_ready_20261031_071521.jpg"
    )
    recog = recognize.Recognizer(None, frame.read_bytes())
    # 隔离其他场景的特征匹配，保留真实的倒计时识别和同帧缓存。
    monkeypatch.setattr(recognize, "_SCENE_RULES", (recognize._match_credit_shop,))
    convert = cv2.cvtColor
    samples = []

    def track_hsv(image, code, *args, **kwargs):
        if code == cv2.COLOR_RGB2HSV:
            samples.append(image)
        return convert(image, code, *args, **kwargs)

    monkeypatch.setattr(cv2, "cvtColor", track_hsv)

    assert recog.get_scene() == Scene.SHOP_CREDIT
    assert recog.get_scene() == Scene.SHOP_CREDIT
    assert len(samples) == 1
    np.testing.assert_array_equal(samples[0], recog.img[870:871, 1530:1531])
