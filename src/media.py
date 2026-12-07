"""视频处理（聊天“查看视频”功能）：ffprobe 校验 + ffmpeg 抽帧。

做法：一段视频按时间均匀抽最多 8 帧（逐帧看图，一次视觉调用带全部帧）。
没有语音转文字路径——本次只看画面、不听声音，调用方必须如实告诉用户。

上限（诚实报错，不许无限放宽；服务器磁盘只剩约 3.4 GiB）：
  单个视频 ≤ 20 MiB；单项目视频总和 ≤ 100 MiB；单项目最多 10 个视频。
帧：JPEG，宽边 ≤ 512 px，质量 80；抽帧在临时目录做，用完即删。
"""
import json
import os
import shutil
import subprocess
import tempfile

VIDEO_MAX_BYTES = 20 * 1024 * 1024
VIDEO_PROJECT_MAX_BYTES = 100 * 1024 * 1024
VIDEO_PROJECT_MAX_COUNT = 10
MAX_FRAMES = 8
FRAME_MAX_WIDTH = 512
FRAME_JPEG_QUALITY = 80

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


class MediaError(Exception):
    pass


def ffmpeg_available():
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def probe_video(path):
    """ffprobe 读视频信息。返回 {duration, width, height, codec}。
    不是视频或 ffprobe 失败抛 MediaError。"""
    if not ffmpeg_available():
        raise MediaError("服务器未安装 ffmpeg，无法处理视频")
    if not os.path.isfile(path):
        raise MediaError("视频文件不存在")
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height,codec_name",
           "-show_entries", "format=duration",
           "-of", "json", path]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
    except Exception as e:
        raise MediaError("ffprobe 调用失败：%s" % e) from None
    if proc.returncode != 0:
        raise MediaError("不是可识别的视频文件（ffprobe 失败）")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception:
        raise MediaError("ffprobe 输出无法解析") from None
    streams = data.get("streams") or []
    if not streams:
        raise MediaError("视频里没有画面轨道")
    st = streams[0]
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    return {
        "duration": duration,
        "width": int(st.get("width") or 0),
        "height": int(st.get("height") or 0),
        "codec": st.get("codec_name") or "",
    }


def check_video_limits(size_bytes, project_video_bytes, project_video_count):
    """上传前的确定性限额检查；超限抛 MediaError（调用方原样返回）。"""
    if size_bytes <= 0:
        raise MediaError("视频文件为空")
    if size_bytes > VIDEO_MAX_BYTES:
        raise MediaError("视频超过 20 MiB 上限（本次 %.1f MiB），请剪短或压小再发"
                         % (size_bytes / 1024 / 1024))
    if project_video_count >= VIDEO_PROJECT_MAX_COUNT:
        raise MediaError("单项目最多 10 个视频，请先删旧视频再发")
    if project_video_bytes + size_bytes > VIDEO_PROJECT_MAX_BYTES:
        raise MediaError("项目视频总和超过 100 MiB 上限，请先删旧视频再发")


def extract_frames(path, max_frames=MAX_FRAMES):
    """均匀抽帧。返回 [(秒, JPEG bytes), ...]，按时间顺序。
    帧图宽边 ≤512 px。临时文件调用方不用管（本函数内部处理）。"""
    info = probe_video(path)
    duration = info["duration"]
    if duration <= 0:
        timestamps = [0.0]
    else:
        n = max_frames
        if duration < n:
            n = max(1, int(duration))
        timestamps = [(duration * (i + 0.5) / n) for i in range(n)]
    tmpdir = tempfile.mkdtemp(prefix="oneos-frames-")
    try:
        frames = []
        for idx, ts in enumerate(timestamps):
            out = os.path.join(tmpdir, "frame-%02d.jpg" % idx)
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(round(ts, 3)),
                   "-i", path, "-frames:v", "1",
                   "-vf", "scale='min(512,iw)':-1",
                   "-q:v", "5", out]
            proc = subprocess.run(cmd, capture_output=True, timeout=60)
            if proc.returncode != 0 or not os.path.isfile(out):
                continue
            with open(out, "rb") as f:
                frames.append((round(ts, 2), f.read()))
        if not frames:
            raise MediaError("抽帧失败：视频无法解码出画面")
        return frames
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
