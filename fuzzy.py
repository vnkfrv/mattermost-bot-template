"""
Сравнение ответа с правильным: регистронезависимо, с допуском опечаток
(расстояние Левенштейна ≤ MAX_DISTANCE) и без учёта порядка слов.
"""

MAX_DISTANCE = 2


def _normalize(s: str) -> str:
    s = (s or "").strip().lower().replace("ё", "е")
    return " ".join(s.split())


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def is_match(answer: str, expected: str, max_distance: int = MAX_DISTANCE) -> bool:
    """True, если ответ достаточно близок к правильному (учитывая перестановку слов)."""
    k = max_distance
    a = _normalize(answer)
    f = _normalize(expected)
    if not a or not f:
        return False

    f_tokens = f.split()
    candidates = {f}
    if len(f_tokens) >= 2:
        candidates.add(" ".join(reversed(f_tokens)))
        candidates.add(" ".join(sorted(f_tokens)))

    for c in candidates:
        if levenshtein(a, c) <= k:
            return True

    # Сравнение по отсортированным токенам (устойчиво к порядку слов).
    if levenshtein(" ".join(sorted(a.split())), " ".join(sorted(f_tokens))) <= k:
        return True
    return False
