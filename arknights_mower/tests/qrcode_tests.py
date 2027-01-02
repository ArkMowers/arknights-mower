import json
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

# 回归覆盖回收站区域、旧版布局及第三方扩大或缩小后的图片导入。
#
# pyzbar 依赖系统 libzbar，Python 回归 CI 会安装该库并执行真实二维码测试。
# 本地缺少该库时跳过本组，避免模块导入失败阻止其他测试收集。

try:
    from arknights_mower.utils import qrcode
except Exception as e:  # 无 libzbar 环境
    qrcode = None
    _SKIP_REASON = f"pyzbar/libzbar 不可用，跳过二维码回归测试: {e}"
else:
    _SKIP_REASON = None


def _plan():
    return {
        "default": {
            "agents": {"room_1": ["德克萨斯", "能天使"], "room_2": ["伊芙利特"]}
        },
        "conf": {"free_blacklist": [], "resting_priority": [], "workaholic": []},
        "backup_plans": [],
    }


def _export_img(plan):
    base = Image.new("RGB", (3000, 1230), (255, 255, 255))
    return qrcode.export(plan, base)


def _legacy_export_img(plan):
    img = Image.new("RGB", (3000, 1230), "white")
    codes = qrcode.encode(json.dumps(plan), n=16)
    positions = [(40 + i * 231, 40) for i in range(7)]
    positions += [(40 + i * 231, 995) for i in range(7)]
    positions += [(2520 + i * 231, 995) for i in range(2)]
    for code, position in zip(codes, positions):
        img.paste(code, position)
    return img


def _add_non_qr_barcode(img):
    patterns = ["wnnnw", "nwnnw", "wwnnn", "nnwnw", "wnwnn", "nwwnn"]
    widths = [3] * 4
    for idx in (0, 2, 4):
        for bar, space in zip(patterns[idx], patterns[idx + 1]):
            widths.extend((9 if bar == "w" else 3, 9 if space == "w" else 3))
    widths.extend([9, 3, 3])
    barcode = Image.new("RGB", (sum(widths) + 40, 100), "white")
    draw = ImageDraw.Draw(barcode)
    left = 20
    for idx, width in enumerate(widths):
        if idx % 2 == 0:
            draw.rectangle((left, 10, left + width - 1, 10), fill="black")
        left += width
    img.paste(barcode, (400, 450))


@unittest.skipIf(qrcode is None, _SKIP_REASON)
class QRCodeDecodeTests(unittest.TestCase):
    def test_non_qr_barcode_does_not_corrupt_plan_data(self):
        plan = _plan()
        for legacy in (False, True):
            for theme in ("light", "dark"):
                with self.subTest(legacy=legacy, theme=theme):
                    img = _legacy_export_img(plan) if legacy else _export_img(plan)
                    _add_non_qr_barcode(img)
                    symbols = qrcode.pyzbar.decode(img)
                    self.assertTrue(
                        any(
                            symbol.type == "I25" and symbol.quality == 1
                            for symbol in symbols
                        )
                    )
                    if theme == "dark":
                        img = ImageChops.invert(img)
                    self.assertEqual(qrcode.decode(img), plan)

    def test_export_keeps_right_side_facilities(self):
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                base = Image.new(
                    "RGB", (2940, 1248), "white" if theme == "light" else "black"
                )
                region = (2500, 960, 2940, 1248)
                base.paste((80, 160, 96), region)
                original = base.copy()
                exported = qrcode.export(_plan(), base, theme)
                self.assertIsNone(ImageChops.difference(base, original).getbbox())
                self.assertIsNone(
                    ImageChops.difference(
                        exported.crop(region), original.crop(region)
                    ).getbbox()
                )
                self.assertEqual(exported.size, base.size)
                self.assertEqual(len(qrcode.encode(json.dumps(_plan()))), 14)
                self.assertEqual(qrcode.decode(exported), _plan())

    def test_narrow_export_keeps_all_qrcodes(self):
        base = Image.new("RGB", (200, 100), "white")
        exported = qrcode.export(_plan(), base)
        self.assertGreater(exported.width, base.width)
        self.assertEqual(qrcode.decode(exported), _plan())

    def test_legacy_fixed_layout_still_imports(self):
        plan = _plan()
        self.assertEqual(qrcode.decode(_legacy_export_img(plan)), plan)

    def test_partial_legacy_scan_retries_before_accepting_fourteen_codes(self):
        plan = _plan()
        img = _legacy_export_img(plan)
        complete = qrcode._scan_and_cover(img.copy())
        self.assertEqual(len(complete), 16)

        def scan_partial_then_complete(work):
            if work.size == img.size:
                work.paste("white", (0, 0, work.width, work.height))
                return complete[:14]
            self.assertIsNotNone(
                ImageChops.difference(
                    work, Image.new("RGB", work.size, "white")
                ).getbbox()
            )
            return complete

        with patch.object(
            qrcode, "_scan_and_cover", side_effect=scan_partial_then_complete
        ) as scan:
            self.assertEqual(qrcode.decode(img), plan)
            self.assertEqual(scan.call_count, 2)

    def test_large_recycling_plan_survives_jpeg(self):
        plan = json.loads(
            (
                Path(__file__).parent / "fixtures/local_backup_plan_20260927.json"
            ).read_text()
        )
        plan["plan1"]["recycle"] = {
            "plans": [{"agent": "艾雅法拉"}, {"agent": "安洁莉娜"}]
        }
        for backup in plan["backup_plans"]:
            backup["plan"]["recycle"] = {"plans": [{"agent": "阿米娅"}]}
            backup["task"]["recycle"] = ["Current", "阿米娅"]
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                base = Image.new(
                    "RGB", (2940, 1248), "white" if theme == "light" else "black"
                )
                img = qrcode.export(plan, base, theme)
                buffer = BytesIO()
                img.save(buffer, format="JPEG")
                buffer.seek(0)
                self.assertEqual(qrcode.decode(Image.open(buffer)), plan)

    def test_round_trip(self):
        plan = _plan()
        self.assertEqual(qrcode.decode(_export_img(plan)), plan)

    def test_larger_canvas_ordering(self):
        # 旧实现在图被加高/整体平移时用 top*2 > 图高 分排会误判底排 → 顺序错乱
        plan = _plan()
        exported = _export_img(plan)
        w, h = exported.size
        big = Image.new("RGB", (w + 400, h + 700), (255, 255, 255))
        big.paste(exported, (120, 300))
        self.assertEqual(qrcode.decode(big), plan)

    def test_downscaled_scale_resilience(self):
        plan = _plan()
        exported = _export_img(plan)
        small = exported.resize(
            (int(exported.width * 0.4), int(exported.height * 0.4)), Image.LANCZOS
        )
        self.assertEqual(qrcode.decode(small), plan)

    def test_blank_image_returns_none(self):
        decode = qrcode.pyzbar.decode
        scanned = []

        def scan(image, *args, **kwargs):
            scanned.append(image.size)
            return decode(image, *args, **kwargs)

        # 窄图保留最长边恰好 8000 和超过上限的情况，避免创建 8000×8000 的空图。
        scales = (1, 2, 3, 4, 6, 8)
        for width, height, expected in (
            (200, 200, scales),
            (1000, 32, scales),
            (1001, 32, scales[:-1]),
            (32, 1001, scales[:-1]),
        ):
            with self.subTest(width=width, height=height):
                scanned.clear()
                image = Image.new("RGB", (width, height), "white")
                with patch.object(qrcode.pyzbar, "decode", scan):
                    self.assertIsNone(qrcode.decode(image))
                self.assertEqual(scanned, [(width * s, height * s) for s in expected])


if __name__ == "__main__":
    unittest.main()
