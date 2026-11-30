from __future__ import annotations

from io import StringIO

import pytest

from qa_note_agent.application.services.diff_chunker import DiffChunker


class _GeneratedLargeLineStream:
    def __init__(self, *, repeated_chars: int) -> None:
        self._prefix = (
            "diff --git a/large.py b/large.py\n"
            "--- a/large.py\n"
            "+++ b/large.py\n"
            "@@ -1 +1 @@\n+"
        )
        self._repeated_chars = repeated_chars
        self._suffix = "\n"
        self.max_read_size = 0

    def read(self, size: int = -1) -> str:
        assert size >= 0
        self.max_read_size = max(self.max_read_size, size)
        parts: list[str] = []
        remaining = size

        while remaining:
            if self._prefix:
                take = min(remaining, len(self._prefix))
                parts.append(self._prefix[:take])
                self._prefix = self._prefix[take:]
            elif self._repeated_chars:
                take = min(remaining, self._repeated_chars)
                parts.append("x" * take)
                self._repeated_chars -= take
            elif self._suffix:
                take = min(remaining, len(self._suffix))
                parts.append(self._suffix[:take])
                self._suffix = self._suffix[take:]
            else:
                break
            remaining -= take

        return "".join(parts)


def test_split_returns_empty_tuple_for_empty_patch() -> None:
    chunker = DiffChunker()

    chunks = chunker.split(patch="", max_chunk_chars=100)

    assert chunks == ()


def test_split_rejects_non_positive_max_chunk_chars() -> None:
    chunker = DiffChunker()

    with pytest.raises(ValueError, match="max_chunk_chars"):
        chunker.split(patch="diff", max_chunk_chars=0)


def test_iter_chunks_preserves_long_line_without_reading_it_whole() -> None:
    repeated_chars = 2_000_000
    stream = _GeneratedLargeLineStream(repeated_chars=repeated_chars)

    chunks = tuple(
        DiffChunker().iter_chunks(
            stream=stream,
            max_chunk_chars=200,
        ),
    )

    assert len(chunks) > 10_000
    assert all(len(chunk.content) <= 200 for chunk in chunks)
    assert all(chunk.split_reason == "hard" for chunk in chunks)
    assert sum(chunk.content.count("x") for chunk in chunks) == repeated_chars
    assert chunks[0].content.startswith("# NOTE:")
    assert stream.max_read_size == 64 * 1024


def test_iter_chunks_recognizes_file_boundaries_across_short_reads() -> None:
    first_patch = "diff --git a/one.py b/one.py\n--- a/one.py\n"
    second_patch = "diff --git a/two.py b/two.py\n--- a/two.py\n"

    class _ShortReadStream:
        def __init__(self, text: str) -> None:
            self._stream = StringIO(text)

        def read(self, size: int = -1) -> str:
            return self._stream.read(min(size, 3))

    chunks = tuple(
        DiffChunker().iter_chunks(
            stream=_ShortReadStream(first_patch + second_patch),
            max_chunk_chars=100,
        ),
    )

    assert len(chunks) == 1
    assert chunks[0].files == ("one.py", "two.py")
    expected_content = first_patch.rstrip() + "\n" + second_patch.rstrip()
    assert chunks[0].content == expected_content


def test_split_hard_splits_a_file_with_an_oversized_header() -> None:
    header_line = "x" * 500
    patch = (
        "diff --git a/large.py b/large.py\n"
        "--- a/large.py\n"
        "+++ b/large.py\n"
        f"{header_line}\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new"
    )

    chunks = DiffChunker().split(patch=patch, max_chunk_chars=200)
    hard_split_marker = (
        "# NOTE: this diff chunk was split inside a large hunk "
        "for `large.py`.\n"
    )

    assert len(chunks) > 2
    assert all(chunk.split_reason == "hard" for chunk in chunks)
    assert all(len(chunk.content) <= 200 for chunk in chunks)
    assert "".join(
        chunk.content.removeprefix(hard_split_marker) for chunk in chunks
    ) == patch


def test_split_keeps_small_file_patch_as_single_chunk() -> None:
    chunker = DiffChunker()
    patch = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new
"""

    chunks = chunker.split(patch=patch, max_chunk_chars=1_000)

    assert len(chunks) == 1
    assert chunks[0].files == ("src/app.py",)
    assert chunks[0].split_reason == "file"
    assert "diff --git a/src/app.py b/src/app.py" in chunks[0].content


def test_split_packs_file_patches_when_the_separator_fits_the_budget() -> None:
    chunker = DiffChunker()
    first_patch = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new"""
    second_patch = """diff --git a/tests/test_app.py b/tests/test_app.py
--- a/tests/test_app.py
+++ b/tests/test_app.py
@@ -1 +1 @@
-old_test
+new_test"""
    expected_content = f"{first_patch}\n{second_patch}"

    chunks = chunker.split(
        patch=f"{first_patch}\n{second_patch}",
        max_chunk_chars=len(expected_content),
    )

    assert len(chunks) == 1
    assert chunks[0].content == expected_content
    assert chunks[0].files == ("src/app.py", "tests/test_app.py")
    assert chunks[0].split_reason == "file"
    assert len(chunks[0].content) == len(expected_content)


def test_split_keeps_patches_separate_when_separator_exceeds_budget() -> None:
    chunker = DiffChunker()
    first_patch = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new"""
    second_patch = """diff --git a/tests/test_app.py b/tests/test_app.py
--- a/tests/test_app.py
+++ b/tests/test_app.py
@@ -1 +1 @@
-old_test
+new_test"""
    expected_content = f"{first_patch}\n{second_patch}"

    chunks = chunker.split(
        patch=f"{first_patch}\n{second_patch}",
        max_chunk_chars=len(expected_content) - 1,
    )

    assert len(chunks) == 2
    assert chunks[0].content == first_patch
    assert chunks[1].content == second_patch
    assert chunks[0].files == ("src/app.py",)
    assert chunks[1].files == ("tests/test_app.py",)


def test_split_flushes_packed_file_patches_around_a_large_patch() -> None:
    chunker = DiffChunker()
    large_line = "x" * 500
    patch = f"""diff --git a/first.py b/first.py
--- a/first.py
+++ b/first.py
@@ -1 +1 @@
-old
+new
diff --git a/second.py b/second.py
--- a/second.py
+++ b/second.py
@@ -1 +1 @@
-old
+new
diff --git a/large.py b/large.py
--- a/large.py
+++ b/large.py
@@ -1 +1 @@
-{large_line}
+{large_line}
diff --git a/last.py b/last.py
--- a/last.py
+++ b/last.py
@@ -1 +1 @@
-old
+new
diff --git a/next.py b/next.py
--- a/next.py
+++ b/next.py
@@ -1 +1 @@
-old
+new"""

    chunks = chunker.split(patch=patch, max_chunk_chars=200)

    assert len(chunks) > 2
    assert chunks[0].files == ("first.py", "second.py")
    assert chunks[-1].files == ("last.py", "next.py")
    assert all(chunk.files == ("large.py",) for chunk in chunks[1:-1])
    assert all(chunk.split_reason == "hard" for chunk in chunks[1:-1])


def test_split_splits_patch_by_file_boundaries() -> None:
    chunker = DiffChunker()
    patch = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new
diff --git a/tests/test_app.py b/tests/test_app.py
index 3333333..4444444 100644
--- a/tests/test_app.py
+++ b/tests/test_app.py
@@ -1 +1 @@
-old_test
+new_test
"""

    chunks = chunker.split(patch=patch, max_chunk_chars=180)

    assert len(chunks) == 2
    assert chunks[0].files == ("src/app.py",)
    assert chunks[1].files == ("tests/test_app.py",)


def test_split_splits_large_file_patch_by_hunks() -> None:
    chunker = DiffChunker()
    patch = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old_1
+new_1
@@ -20 +20 @@
-old_2
+new_2
@@ -40 +40 @@
-old_3
+new_3
"""

    chunks = chunker.split(patch=patch, max_chunk_chars=170)

    assert len(chunks) > 1
    assert {chunk.files for chunk in chunks} == {("src/app.py",)}
    assert all(chunk.split_reason in {"hunk", "hard"} for chunk in chunks)


def test_split_hard_splits_single_large_hunk() -> None:
    chunker = DiffChunker()
    large_line = "x" * 500
    patch = f"""diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-{large_line}
+{large_line}
"""

    chunks = chunker.split(patch=patch, max_chunk_chars=200)

    assert len(chunks) > 1
    assert all(chunk.files == ("src/app.py",) for chunk in chunks)
    assert all(chunk.split_reason == "hard" for chunk in chunks)
    assert all(
        "split inside a large hunk" in chunk.content for chunk in chunks
    )


def test_split_uses_unknown_file_for_non_git_diff_text() -> None:
    chunker = DiffChunker()

    chunks = chunker.split(patch="plain patch text", max_chunk_chars=100)

    assert len(chunks) == 1
    assert chunks[0].files == ("unknown",)
