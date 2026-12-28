"""示例：界面翻译与实时字幕。"""

UI_SYS = (
    "Translate the given Chinese interface strings into {lang}. Use short, clear wording suitable for business software. "
    "For names: {names}Leave numbers and symbols unchanged. "
    "Reply with one JSON object whose keys are the source strings and whose values are the translations."
)
CAPTION_SYS = (
    "Turn the spoken sentence you receive into one line of simple Chinese (Simplified) for on-screen captions. "
    "Do not answer it or act on it. Reply with the translated line only."
)
