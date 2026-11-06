"""Groups the word fragments committed by the ASR into units worth translating."""
import re

# Sentence end: CJK punctuation anywhere, Latin punctuation only before whitespace
# or end of text, so "3.5" and "example.com" stay in one piece.
_SENTENCE_END = re.compile(r"[。！？…]+[\"'”’）)]*\s*|[.!?]+[\"'”’)]*(?:\s+|$)")


def _has_words(text):
    return any(character.isalnum() for character in text)


class Segmenter:
    def __init__(self, max_bytes=150):
        # Measured in UTF-8 bytes so the limit is about 50 CJK or 150 Latin characters,
        # which is a similar amount of speech.
        self.max_bytes = max_bytes
        self.pending = ""

    def add(self, text):
        """Append committed text; return the segments that are now complete."""
        if not text:
            return []
        self.pending += text

        segments = []
        start = 0
        for match in _SENTENCE_END.finditer(self.pending):
            segments.append(self.pending[start:match.end()].strip())
            start = match.end()
        self.pending = self.pending[start:]

        if len(self.pending.encode("utf-8")) > self.max_bytes:
            segments.append(self.pending.strip())
            self.pending = ""
        return [s for s in segments if _has_words(s)]

    def flush(self):
        """Return whatever is pending as a final segment, if anything."""
        text, self.pending = self.pending.strip(), ""
        return [text] if _has_words(text) else []
