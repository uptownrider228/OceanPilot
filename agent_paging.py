"""提取商品展示范围；偏移与长度由程序计算，不从模型草稿读取。"""

from dataclasses import dataclass
import re
import unicodedata


DEFAULT_ITEM_PAGE_SIZE = 3
MAX_ITEM_PAGE_SIZE = 18


_DIGITS = {ch: i for i, ch in enumerate("零一二三四五六七八九")}
_DIGITS.update({"〇": 0, "两": 2, "兩": 2})
_UNITS = {"十": 10, "百": 100, "千": 1000}
_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
          "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety").split()
_ENGLISH = dict(zip(_WORDS, (*range(21), *range(30, 100, 10))))
_CN_NUMBER = r"[0-9零〇一二两兩三四五六七八九十百千万萬]{1,12}"
_EN_TENS = "|".join(word for word, number in _ENGLISH.items() if number >= 20)
_EN_ONES = "|".join(word for word, number in _ENGLISH.items() if 0 < number < 10)
_EN_NUMBER = (r"(?:[0-9]{1,12}|(?:" + _EN_TENS + r")(?:[- ](?:" + _EN_ONES + r"))?|"
              + "|".join(sorted((word for word, number in _ENGLISH.items() if number < 20),
                                key=len, reverse=True)) + r")")
_CN_ROW = r"(?:笔|筆|条|條|行|项|項|个|個|款|件|种|種)"
_EN_ROW = r"(?:items?|products?|rows?|details?|records?|lines?|examples?)"
_CN_RANGE = re.compile(rf"(?:从|從)?第\s*({_CN_NUMBER})\s*{_CN_ROW}?\s*(?:到|至|[-–—~])\s*第?\s*({_CN_NUMBER})\s*{_CN_ROW}")
_EN_RANGE = re.compile(rf"\b{_EN_ROW}\s+(\d{{1,12}})\s*(?:to|through|[-–—])\s*(\d{{1,12}})\b", re.I)
_CN_SIZE = re.compile(rf"(?:前|首|头|頭|最多|不超过|只要|仅需|僅需|(?:再)?(?:列出?|显示|顯示|展示|查看|给我|給我|来|來|看|取|举|舉))"
                      rf"\s*(?:出|我)?\s*({_CN_NUMBER})\s*{_CN_ROW}|"
                      rf"(?<![-0-9])({_CN_NUMBER})\s*{_CN_ROW}\s*(?:商品|货品|貨品|产品|產品|物料|明细|明細|样例|樣例|示例|例子)")
_CN_UNITLESS_TOP = re.compile(rf"(?:前|首|头|頭)\s*({_CN_NUMBER})\s*(?=$|[,，;；。.!！?？])")
_EN_SIZE = re.compile(rf"\b(?:top|first|next|last\s+page\s+(?:of)|at\s+most|up\s+to)\s+({_EN_NUMBER})(?![\w-])"
                      rf"|(?<![\w-])({_EN_NUMBER})\s+(?:item\s+)?{_EN_ROW}\b", re.I)
_SIZE_SETTING = re.compile(rf"(?:每页|每頁|一页|一頁)\s*(?:展示|显示|顯示|列出?|给|給)?\s*({_CN_NUMBER})\s*{_CN_ROW}"
                           rf"|\b({_EN_NUMBER})\s+(?:(?:item\s+)?{_EN_ROW}\s+)?per\s+page\b", re.I)
_PAGE = re.compile(rf"第\s*({_CN_NUMBER})\s*[页頁]|\bpage\s+({_EN_NUMBER})(?![\w-])", re.I)
_NEXT = re.compile(r"下(?:一|1)?[页頁批]|下一组|下一組|下(?:面|一组)的|翻页|翻頁|"
                   r"\b(?:next\s+(?:page|batch|set)|show\s+more|more\s+(?:items|products|rows))\b", re.I)
_PREVIOUS = re.compile(r"上(?:一|1)?[页頁批]|上一组|上一組|\b(?:prev(?:ious)?\s+(?:page|batch)|go\s+back\s+a\s+page)\b", re.I)
_MORE = re.compile(rf"(?:再|继续|繼續)\s*(?:给我|給我|看|展示|列出?|显示|顯示|来|來)?\s*{_CN_NUMBER}\s*{_CN_ROW}"
                   rf"|\b(?:another|next)\s+{_EN_NUMBER}\s+{_EN_ROW}\b"
                   r"|^\s*(?:继续(?:看|展示)?|繼續(?:看|展示)?|更多|continue|more)\s*[。.!！?？]*\s*$", re.I)
_ALL = re.compile(r"(?:全部|所有|全量|完整|逐一|逐条|逐條)"
                  r"(?:的)?(?:匹配的)?(?:商品|货品|貨品|产品|產品|物料|明细|明細|清单|清單|记录|記錄)"
                  r"|(?:显示|顯示|展示|列出|给我|給我)(?:全部|所有|全量)"
                  r"|\b(?:all|every)\s+(?:the\s+)?(?:matching\s+)?(?:item\s+)?(?:items?|products?|rows?|records?)\b", re.I)


@dataclass(frozen=True)
class ItemPage:
    offset: int = 0
    limit: int = DEFAULT_ITEM_PAGE_SIZE
    requested_limit: int | None = None
    explicit: bool = False
    all_requested: bool = False


def _number(value):
    value = value.lower()
    if value.isascii() and value.isdecimal():
        return int(value)
    english = value.replace("-", " ").split()
    if english and all(part in _ENGLISH for part in english):
        numbers = [_ENGLISH[part] for part in english]
        return sum(numbers) if len(numbers) == 1 or (len(numbers) == 2 and numbers[0] >= 20 and 0 < numbers[1] < 10) else 0

    # 十、二十五、两百零三、一〇 等常见写法；不接收分数或小数。
    if value and all(ch in _DIGITS or ch.isascii() and ch.isdecimal() for ch in value):
        return int("".join(str(_DIGITS[ch]) if ch in _DIGITS else ch for ch in value))
    total, section, leading = 0, 0, ""
    for ch in value:
        if ch in _DIGITS or ch.isascii() and ch.isdecimal():
            leading += str(_DIGITS[ch]) if ch in _DIGITS else ch
        elif ch in _UNITS:
            section += int(leading or "1") * _UNITS[ch]
            leading = ""
        elif ch in "万萬" and not total:
            total = (section + int(leading or "0") or 1) * 10000
            section, leading = 0, ""
        else:
            return 0
    return total + section + int(leading or "0")


def _normalized(prompt):
    return unicodedata.normalize("NFKC", prompt).strip(" \t\n。.!！?？")


def _value(match):
    return _number(next(value for value in match.groups() if value is not None)) if match else 0


def is_page_followup(prompt):
    """明确的翻页措辞可恢复上一轮商品筛选条件，而不靠门店名猜测。"""
    text = _normalized(prompt)
    return bool(_NEXT.search(text) or _PREVIOUS.search(text) or _MORE.search(text)
                or _CN_RANGE.search(text) or _EN_RANGE.search(text) or _PAGE.search(text))


def parse_item_page(prompt, *, previous=None):
    """解析行数、行区间和翻页。无明确要求时显示三行，有上限的请求会如实提示。"""
    text = _normalized(prompt)
    if match := _CN_RANGE.search(text) or _EN_RANGE.search(text):
        start, end = map(_number, match.groups())
        if 0 < start <= end:
            size = end - start + 1
            return ItemPage(start - 1, min(size, MAX_ITEM_PAGE_SIZE), size, True)

    setting = _value(_SIZE_SETTING.search(text))
    count = setting or _value(_CN_SIZE.search(text) or _EN_SIZE.search(text) or _CN_UNITLESS_TOP.search(text))
    page_number = _value(_PAGE.search(text))
    previous_window = previous is not None and (is_page_followup(prompt) or setting)
    size = count or (previous.limit if previous_window else DEFAULT_ITEM_PAGE_SIZE)
    all_requested = not count and bool(_ALL.search(text))
    if all_requested:
        size = MAX_ITEM_PAGE_SIZE
    limit = min(size, MAX_ITEM_PAGE_SIZE)
    offset = 0
    if page_number:
        offset = (page_number - 1) * size
    elif previous_window:
        if _PREVIOUS.search(text):
            offset = max(0, previous.offset - limit)
        elif _NEXT.search(text) or _MORE.search(text):
            offset = previous.offset + previous.limit
    return ItemPage(offset, limit, count or None, bool(count or page_number or all_requested or previous_window),
                    all_requested)
