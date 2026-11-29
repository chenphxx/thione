"""重复图片检测工作线程"""

import math

from PIL import Image, ImageOps

from .constants import HASH_THRESHOLD

#: 感知哈希的 8 x 8 位宽, 用于把汉明距离换算成相似度
HASH_SIZE = 8
HASH_BITS = HASH_SIZE * HASH_SIZE

#: 计算低频 DCT 系数前先缩放到 32 x 32
_HASH_SOURCE_SIZE = HASH_SIZE * 4

#: 复用 DCT 基函数, 避免每个文件重复计算三角函数
_DCT_BASIS = tuple(
    tuple(
        math.cos(math.pi * (2 * x + 1) * frequency
                 / (2 * _HASH_SOURCE_SIZE))
        for x in range(_HASH_SOURCE_SIZE)
    )
    for frequency in range(HASH_SIZE)
)


def perceptual_hash(image, hash_size=HASH_SIZE):
    """计算低频 DCT 感知哈希, 用于判断两张图片的视觉相似度.

    先去掉 EXIF 方向再转成灰度并缩放到 32 x 32, 然后取左上角 8 x 8
    低频频段, 以中位数为界生成 64 位哈希. 相比只比较相邻像素明暗的
    dHash, 低频结构对缩放和重新压缩更稳定, 同时能减少同一背景和
    相似构图造成的误判.

    @param image: 已打开的 Pillow 图片
    @param hash_size: 每行和每列保留的低频系数数量
    @return: 整数形式的感知哈希值
    """
    source_size = hash_size * 4
    if source_size == _HASH_SOURCE_SIZE:
        basis = _DCT_BASIS
    else:
        basis = tuple(
            tuple(
                math.cos(math.pi * (2 * x + 1) * frequency
                         / (2 * source_size))
                for x in range(source_size)
            )
            for frequency in range(hash_size)
        )
    gray = ImageOps.exif_transpose(image).convert("L").resize(
        (source_size, source_size), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())

    # 二维 DCT 可拆成两次一维 DCT: 先横向计算每一行, 再纵向计算低频列
    horizontal = []
    for row_index in range(source_size):
        offset = row_index * source_size
        row = pixels[offset:offset + source_size]
        horizontal.append([
            sum(row[x] * basis[frequency][x] for x in range(source_size))
            for frequency in range(hash_size)
        ])

    coefficients = []
    for frequency_x in range(hash_size):
        for frequency_y in range(hash_size):
            coefficients.append(sum(
                horizontal[y][frequency_x] * basis[frequency_y][y]
                for y in range(source_size)
            ))

    # DC 分量保留为固定位, 其余系数按中位数生成 63 个结构位
    low_frequency = coefficients[1:]
    median = sorted(low_frequency)[len(low_frequency) // 2]
    value = 1
    for coefficient in low_frequency:
        value = (value << 1) | int(coefficient > median)
    return value


def dedupe_worker(file_list, progress_queue, stop_event,
                  hash_func=perceptual_hash, threshold=HASH_THRESHOLD):
    """在后台线程中计算感知哈希并按相似度分组

    通过 progress_queue 发送消息:
      ("progress", processed, total) - 进度
      ("distances", {路径: 与组内参考图的汉明距离}) - 分组的距离情况
      ("result", groups)             - 重复分组结果
      ("done",)                      - 正常完成
      ("stopped",)                   - 被终止

    @param file_list 待扫描的图片路径
    @param progress_queue 用于向界面发送进度和结果的队列
    @param stop_event 用于请求终止扫描的事件
    @param hash_func 将 Pillow 图片转换为哈希值的函数
    @param threshold 两个哈希值允许的最大汉明距离
    @return 无
    """
    total = len(file_list)
    processed = 0
    hashes = []
    distances = {}
    for path in file_list:
        if stop_event.is_set():
            progress_queue.put(("stopped",))
            return
        try:
            with Image.open(path) as im:
                h = hash_func(im)
        except Exception:
            h = None
        hashes.append((h, path))
        processed += 1
        progress_queue.put(("progress", processed, total))

    groups = []
    used = [False] * len(hashes)
    for i, (hi, pi) in enumerate(hashes):
        if stop_event.is_set():
            progress_queue.put(("stopped",))
            return
        if used[i] or hi is None:
            continue
        group = [pi]
        used[i] = True
        # 组内参考图到各成员的最小距离, 用来描述这一组的相似程度
        closest = None
        for j in range(i + 1, len(hashes)):
            hj, pj = hashes[j]
            if used[j] or hj is None:
                continue
            try:
                if isinstance(hi, int) and isinstance(hj, int):
                    distance = (hi ^ hj).bit_count()
                else:
                    distance = abs(hi - hj)
                if distance <= threshold:
                    group.append(pj)
                    used[j] = True
                    distances[pj] = distance
                    if closest is None or distance < closest:
                        closest = distance
            except Exception:
                pass
        if len(group) > 1:
            groups.append(group)
            distances[pi] = closest if closest is not None else 0
    progress_queue.put(("distances", distances))
    progress_queue.put(("result", groups))
    progress_queue.put(("done",))
