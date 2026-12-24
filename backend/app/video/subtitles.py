"""讲题视频字幕：分镜段表转 SRT 字幕文件。

每段旁白一个字幕块，起止时间取自音频时钟的段表，与语音天然对齐。
烧录由渲染层执行（ffmpeg libass），这里只产字幕文本。
"""

from __future__ import annotations


def _format_timestamp(seconds: float) -> str:
    """SRT 时间戳：HH:MM:SS,mmm（毫秒向下取整，避免块尾越界）。"""
    milliseconds = int(seconds * 1000)
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_srt(storyboard: dict, scene_times: list[dict]) -> str:
    """按段表生成 SRT 文本：每段旁白一块，段落顺序即块序。"""
    blocks: list[str] = []
    for scene, timing in zip(storyboard["scenes"], scene_times):
        start = timing["start"]
        end = start + timing["duration"]
        blocks.append(
            f"{timing['index'] + 1}\n"
            f"{_format_timestamp(start)} --> {_format_timestamp(end)}\n"
            f"{scene['speech']}\n"
        )
    return "\n".join(blocks)


# libass 烧录样式：中文字体、白字黑边、贴底部留边
BURN_STYLE = "FontName=Noto Sans CJK SC,FontSize=13,Outline=1,Shadow=0,MarginV=16"
