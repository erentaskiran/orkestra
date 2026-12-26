"""The questions of a round's result and the answers that the round gives for them: which are good, and their text."""
import unicodedata

from ..brief import render


MOST_ANSWERS = 4
MOST_LETTERS = 200


def _sentence(value):
    return (isinstance(value, str) and len(value) <= MOST_LETTERS
            and not any(unicodedata.category(ch) in render.UNPRINTABLE for ch in value))


def _given(value):
    return value if value and value.strip() else None


def _good(entry):
    """entry with every key there when it keeps the limits, else None."""
    answers = entry.get("answers") if isinstance(entry, dict) else None
    if not isinstance(answers, list) or not 1 <= len(answers) <= MOST_ANSWERS:
        return None
    for answer in answers:
        if not isinstance(answer, dict) or not _sentence(answer.get("text")) or not answer["text"].strip():
            return None
        if answer.get("cost") is not None and not _sentence(answer["cost"]):
            return None
    advised, why = entry.get("advised"), entry.get("why")
    if advised is not None and (type(advised) is not int or not 0 <= advised < len(answers)):
        return None
    if why is not None and not _sentence(why):
        return None
    return {"answers": [{"text": a["text"], "cost": _given(a.get("cost"))} for a in answers],
            "advised": advised, "why": _given(why)}


def pairs(result):
    """(question, its good entry or None) for each question of result. choices of another length than questions, or of
    another type, gives None for each."""
    asked, given = result.get("questions"), result.get("choices")
    if not isinstance(asked, list):
        return []
    if not isinstance(given, list) or len(given) != len(asked):
        given = [None] * len(asked)
    return [(q, _good(entry)) for q, entry in zip(asked, given) if isinstance(q, str)]


def block(question, entry):
    """question and below it the answers of entry, numbered from 1, each with its cost when it has one."""
    lines = [question]
    for n, answer in enumerate(entry["answers"] if entry else (), 1):
        lines.append(f"   {n}. {answer['text']}")
        if answer["cost"]:
            lines.append(f"      Cost: {answer['cost']}")
    return "\n".join(lines)
