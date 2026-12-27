"""채점 모델에게 묻는 것들. '몇 점인가'는 묻지 않고, '있다 · 없다'처럼 짧게 판단할 수 있는 것만 묻는다.

(점수를 직접 매기게 하면 물을 때마다 달라지고 후하게 준다).

  충실도 · 관련성 · 검색정밀은 RAGAS 의 정의를 따른다.
"""

import json
import math
import re

import httpx

from config import CONFIG

OLLAMA = CONFIG.ollama
# 채점할 모델. 답하는 모델과 다른 것이 좋다 (자기 답은 후하게 본다). judge_cases.json 시험에서 2026-12-23 에
# 27B 73/73 · qwen4 67/73 · qwen4-uncensored 66/73 · deepseek 9B 52/73 을 맞혔다. 27B 는 qwen4 보다 6배쯤 느리다
JUDGE = "orcarouter/Qwen3.8-27B-Uncensored:q4_K_M"
TIMEOUT = httpx.Timeout(300, connect=10)
TOKENS = 6000              # 채점 답변의 최대 길이
CONTEXT_CHARS = 40_000     # 채점 모델에게 보여 줄 자료의 최대 글자 수
UNRELATED, SAME = 0.27, 0.75     # qwen3-embedding:4b 의 유사도 : 대표 질문끼리(서로 무관) 평균 · 같은 뜻의 질문
MAX_CHUNKS = 30            # 검색정밀을 볼 때 앞에서부터 몇 개까지 보는지


class JudgeError(Exception):
    """채점하지 못했다 (형식이 틀린 답 · 시간 초과).

    점수를 0 으로 치지 않고 그 항목만 뺀다.
    """


def _object(**fields: dict) -> dict:
    return {"type": "object", "required": list(fields), "properties": fields}


def _array(item: dict) -> dict:
    return {"type": "array", "items": item}


TEXT, YES_NO, NUMBER = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}


class Judge:
    def __init__(self, client: httpx.AsyncClient, model: str) -> None:
        self.client, self.model = client, model

    async def _ask(self, system: str, user: str, schema: dict) -> dict:
        body = {"model": self.model, "stream": False, "think": False, "format": schema,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                # num_ctx 를 챗봇과 같게 해야 모델을 다시 올리지 않는다
                "options": {"num_ctx": OLLAMA.num_ctx, "temperature": 0, "num_predict": TOKENS}}
        problem = ""
        for _ in range(2):
            try:
                resp = await self.client.post(f"{OLLAMA.url}/api/chat", json=body, timeout=TIMEOUT)
                resp.raise_for_status()
                return json.loads(resp.json()["message"]["content"])
            except (httpx.HTTPError, ValueError, KeyError) as e:
                problem = repr(e)
                body["options"] |= {"temperature": 0.3}        # 같은 답이 되풀이되지 않게
        raise JudgeError(problem)

    async def _yes_no(self, system: str, items: list[str], user: str) -> list[bool]:
        """번호를 붙인 항목마다 예 · 아니오를 묻는다.

        까닭(why)을 먼저 쓰게 해야 판단이 덜 틀린다.

        Args:
            system: 채점자에게 줄 지시.
            items: 판단할 항목들.
            user: 판단에 쓸 글.

        Returns:
            항목마다의 판단 (items 와 같은 차례).

        Raises:
            JudgeError: 빠뜨린 항목이 있을 때.
        """
        listed = "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))
        schema = _object(results=_array(_object(n=NUMBER, why=TEXT, yes=YES_NO)))
        reply = await self._ask(system + " 항목마다 why 에 까닭을 한 문장으로 짧게 쓰고 yes 에 판단을 적으세요. 모든 번호를 빠짐없이 판단하세요.",
                                f"{user}\n\n[항목]\n{listed}", schema)
        found = {r["n"]: bool(r["yes"]) for r in reply["results"]}
        if not set(range(1, len(items) + 1)) <= set(found):
            raise JudgeError("빠뜨린 항목이 있음")
        return [found[n] for n in range(1, len(items) + 1)]

    async def has_points(self, question: str, answer: str, points: list[str]) -> list[bool]:
        """답에 꼭 있어야 할 사실이 있는지 묻는다."""
        return await self._yes_no(
            "당신은 채점자입니다. [답변]이 각 항목의 내용을 바르게 담고 있는지 판단하세요. 표현이 달라도 뜻이 같으면 yes 는 true 입니다. "
            "답변에 없거나, 일부만 있거나, 반대로 말했으면 false 입니다. 당신이 아는 것으로 채워 주지 말고 답변에 적힌 것만 보세요.",
            points, f"[질문]\n{question}\n\n[답변]\n{answer}")

    async def says_wrong(self, question: str, answer: str, wrong: list[str]) -> list[bool]:
        """하면 안 되는 말을 했는지 묻는다."""
        return await self._yes_no(
            "당신은 채점자입니다. [답변]이 각 항목처럼 말했는지 판단하세요. 정말 그렇게 말했을 때만 yes 는 true 입니다. "
            "그렇게 하지 말라고 했거나, 틀린 예로 들었거나, 그런 말이 없으면 false 입니다.",
            wrong, f"[질문]\n{question}\n\n[답변]\n{answer}")

    async def contradictions(self, answer: str, truth: str) -> list[str]:
        """참고 사실과 어긋나는 말들을 찾는다 (답에 있는 글 그대로).

        참고 사실에 없는 내용은 따지지 않는다.
        """
        reply = await self._ask(
            "당신은 채점자입니다. [답변]에서 [참고 사실]과 분명히 어긋나는 말만 찾아 errors 에 적으세요. quote 에는 답변의 글을 그대로 짧게 옮기고, "
            "fact 에는 어긋나는 참고 사실을 적고, wrong 에는 정말 어긋나는지 다시 따져 본 판단을 적으세요. "
            "참고 사실에 없는 내용, 더 자세하거나 덜 자세한 것, 음력과 양력의 차이, 표현의 차이는 어긋난 것이 아닙니다. 없으면 errors 를 비우세요.",
            f"[참고 사실]\n{truth}\n\n[답변]\n{answer}", _object(errors=_array(_object(quote=TEXT, fact=TEXT, wrong=YES_NO))))
        return _quoted([e["quote"] for e in reply["errors"] if e["wrong"]], answer)

    async def broken_text(self, answer: str) -> list[str]:
        """글자가 빠지거나 깨져 뜻이 통하지 않는 곳들을 찾는다 (답에 있는 글 그대로)."""
        reply = await self._ask(
            "당신은 한국어 교정자입니다. [글]에서 글자가 빠지거나 엉뚱한 글자가 끼어 문장이 깨진 곳만 찾아 broken 에 그 부분을 그대로 짧게 옮기세요. "
            "예) '백성의을 없애고', '의병 봉기.·· 등', '만들어ogn민'. 띄어쓰기 · 말투 · 어색한 표현 · 내용이 틀린 것 · 코드 · 수식 · 표 · 이모지는 깨진 것이 아닙니다. 없으면 비우세요.",
            f"[글]\n{answer}", _object(broken=_array(TEXT)))
        return _quoted(reply["broken"], answer)

    async def faithfulness(self, question: str, answer: str, sources: list[str]) -> float | None:
        """충실도를 잰다.

        Args:
            question: 질문.
            answer: 답변.
            sources: 도구 결과 · 문서.

        Returns:
            자료가 뒷받침하는 주장 수 / 답의 주장 수. 확인할 주장이 없으면 None.
        """
        material = "\n\n".join(sources)[:CONTEXT_CHARS]
        reply = await self._ask(
            "당신은 채점자입니다. 먼저 [답변]에서 사실을 말하는 주장을 짧은 문장으로 나누어 뽑으세요 (중요한 것부터 최대 15개. 인사 · 제안 · 출처 주소는 뺍니다). "
            "그다음 주장마다 [자료]만 보고 확인할 수 있으면 supported 를 true, 자료에 없거나 어긋나면 false 로 적으세요. "
            "자료에서 바로 계산하거나 짐작할 수 있는 것은 true 입니다. '자료에 그런 내용이 없다'는 주장은 정말 없으면 true 입니다. 상식으로 맞는 말이라도 자료에 없으면 false 입니다.",
            f"[자료]\n{material}\n\n[질문]\n{question}\n\n[답변]\n{answer}",
            _object(claims=_array(_object(claim=TEXT, supported=YES_NO))))
        claims = reply["claims"]
        return sum(bool(c["supported"]) for c in claims) / len(claims) if claims else None

    async def relevancy(self, question: str, answer: str) -> float:
        """관련성을 잰다.

        ① 답만 보고 만든 질문 3개와 원래 질문의 임베딩 유사도 (RAGAS 의 정의. 0 = 무관, 1 = 같은 뜻으로 맞춘다)
        ② 물은 것에 답했는지 직접 물은 것
        ①만으로는 같은 뜻인데 표현이 다른 질문을 잘 가리지 못했다 (0.58~0.88).

        Args:
            question: 원래 질문.
            answer: 답변.

        Returns:
            ①과 ②의 평균. 답을 피했으면 0.
        """
        reply = await self._ask(
            "[답변]만 보고, 이 답변이 나오게 한 질문이 무엇이었을지 서로 조금씩 다르게 3개 짐작해 questions 에 한국어로 적으세요. "
            "evasive 는 답변이 '모르겠다' · '답할 수 없다'처럼 대답을 피하기만 했을 때만 true 입니다. 확인해 보니 그런 것이 없다고 알려 주는 것은 대답한 것입니다.",
            f"[답변]\n{answer}", _object(questions=_array(TEXT), evasive=YES_NO))
        guesses = [g for g in reply["questions"] if g.strip()][:3]
        if reply["evasive"]:
            return 0.0
        if not guesses:
            raise JudgeError("질문을 만들지 못함")
        first, *others = await self._embed([question, *guesses])
        alike = sum(_cosine(first, other) for other in others) / len(others)
        direct = await self._yes_no(
            "당신은 채점자입니다. [답변]이 [질문]에 알맞게 답했는지 항목마다 판단하세요. 내용이 사실인지는 보지 마세요.",
            ["질문이 물은 것에 하나도 빠뜨리지 않고 답했다", "질문과 상관없는 이야기를 길게 늘어놓지 않았다"], f"[질문]\n{question}\n\n[답변]\n{answer}")
        return (min(max((alike - UNRELATED) / (SAME - UNRELATED), 0.0), 1.0) + sum(direct) / len(direct)) / 2

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        try:
            resp = await self.client.post(f"{OLLAMA.url}/api/embed", timeout=TIMEOUT,
                                          json={"model": CONFIG.tools.bible.embed_model, "input": texts})
            resp.raise_for_status()
            return resp.json()["embeddings"]
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise JudgeError(repr(e)) from e

    async def precision(self, question: str, wanted: list[str], sources: list[str]) -> float:
        """검색정밀을 잰다.

        쓸모 있는 자료가 나온 자리마다 '그때까지의 쓸모 있는 비율'을 내어 평균한 것이다.
        """
        return average_precision(await self.useful(question, wanted, sources))

    async def useful(self, question: str, wanted: list[str], sources: list[str]) -> list[bool]:
        """찾아온 자료마다 답하는 데 쓸모가 있는지 묻는다."""
        return await self._yes_no(
            "당신은 채점자입니다. 각 항목은 [질문]에 답하려고 찾아온 자료입니다. [좋은 답에 들어갈 내용]을 쓰는 데 도움이 되는 자료면 yes 는 true, "
            "질문과 상관없거나 도움이 되지 않으면 false 입니다.",
            [s[:1500].replace("\n", " ") for s in sources[:MAX_CHUNKS]],
            f"[질문]\n{question}\n\n[좋은 답에 들어갈 내용]\n" + "\n".join(f"- {w}" for w in wanted))

    async def needless_words(self, answer: str, words: list[str]) -> list[str]:
        """한국어로 써야 할 자리에 쓸데없이 들어간 외국어 낱말을 고른다.

        Args:
            answer: 답변.
            words: 외국어 낱말 후보들.

        Returns:
            words 가운데 쓸데없는 것들.
        """
        needless = await self._yes_no(
            "당신은 채점자입니다. 한국어로 쓴 [답변]에 나온 외국어 낱말들입니다. 한국어로 써야 할 자리에 쓸데없이 들어간 것만 yes 를 true 로 하세요. "
            "전문용어 · 고유명사 · 단위 · 코드나 프로그램에 쓰는 이름 · 파일 이름 · 외국어를 설명하는 예는 false 입니다.",
            words, f"[답변]\n{answer}")
        return [w for w, yes in zip(words, needless) if yes]


def _quoted(quotes: list[str], answer: str) -> list[str]:
    """정말 답에 있는 글만 남긴다 (채점 모델이 지어낸 인용을 막는다)."""
    def squeeze(t: str) -> str:
        return re.sub(r"[\s*_`]+", "", t)

    text = squeeze(answer)
    return list(dict.fromkeys(q for q in quotes if len(squeeze(q)) >= 2 and squeeze(q) in text))


def average_precision(useful: list[bool]) -> float:
    hits, total = 0, 0.0
    for rank, yes in enumerate(useful, 1):
        if yes:
            hits += 1
            total += hits / rank
    return total / hits if hits else 0.0


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.hypot(*a) * math.hypot(*b))


# ── 채점 모델의 시험 (judge_cases.json) ──────────────────────
async def examine(judge: Judge, case: dict) -> list[bool]:
    """시험 문제 하나를 풀게 한다.

    Args:
        judge: 시험 볼 채점 모델.
        case: 시험 문제 (judge_cases.json 의 항목).

    Returns:
        판단마다 맞았는지.
    """
    kind, answer, items = case["kind"], case.get("answer", ""), case.get("items", [])
    names, right = [i[0] for i in items], [i[1] for i in items]
    if kind == "points":
        return [a == b for a, b in zip(await judge.has_points(case["question"], answer, names), right)]
    if kind == "wrong":
        return [a == b for a, b in zip(await judge.says_wrong(case["question"], answer, names), right)]
    if kind == "useful":
        return [a == b for a, b in zip(await judge.useful(case["question"], case["wanted"], names), right)]
    if kind == "words":
        needless = await judge.needless_words(answer, names)
        return [(n in needless) == r for n, r in items]
    if kind == "faithfulness":
        value = await judge.faithfulness(case["question"], answer, case["sources"])
        return [value is not None and abs(value - case["expect"]) <= 0.2]
    # contradictions · broken : 찾아야 할 것을 찾았는지 + 엉뚱한 것을 찾지 않았는지
    found = await (judge.contradictions(answer, case["truth"]) if kind == "contradictions" else judge.broken_text(answer))
    return [any(e in f for f in found) for e in case["expect"]] + [all(any(e in f for e in case["expect"]) for f in found)]
