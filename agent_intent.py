"""仅判定本轮是否请求外部运输数据；门店、商品等实体仍由模型和台账解析。"""

from dataclasses import dataclass
import re
import unicodedata


_TERMS = re.compile(
    r"(?P<eta>预计到港(?:时间)?|预计什么时候到(?:港)?|什么时候到(?:港|达)?|多久到港|到港时间|到港"
    r"|(?a:\b(?:eta|(?:estimated |expected )?(?:time of arrival|arrival time)|when (?:will (?:it|they|the \w+) )?arrive)\b))"
    r"|(?P<status>运输(?:状态|进度|进展)|物流(?:状态|进度|进展)|发运状态|是否(?:已)?在途"
    r"|(?:现在|目前)(?:都)?(?:到|运到|走到|在)(?:哪|哪里|什么位置)|柜(?:子)?(?:现在|目前)?(?:都)?在哪"
    r"|(?a:\b(?:transport status|shipment status|shipping status|delivery status|in transit)\b)"
    r"|(?a:\bwhere\s+(?:are|is)\s+(?:(?:all|these|those|our|my|the|current|imported)\s+)*"
    r"(?:containers?|boxes|shipments?|they|it)\b(?!\s+(?:numbers?|ids?|identifiers?|labels?|listed|written|shown|on the (?:table|form))))"
    r"|(?a:\b(?:current|latest)\s+(?:container|shipment)\s+location\b))"
    r"|(?P<vessel>航次|船名|船位|船舶(?:位置|信息)?|(?a:\b(?:vessel|voyage|ship location|ais|mmsi)\b))"
    r"|(?P<schedule>船期|(?a:\b(?:schedule changes?|schedule history|schedule monitoring)\b))"
    r"|(?P<timeline>运输(?:节点|时间线|轨迹)|物流(?:节点|时间线|轨迹)|(?a:\b(?:timeline|tracking events)\b))"
    r"|(?P<tracking>跟踪|追踪|(?a:\b(?:track(?:ing)?|shipment tracking)\b))", re.I,
)
_LEDGER = re.compile(r"商品|货品|产品|物料|台账|货品清单|装了(?:什么|啥)|装的什么|有哪些货"
                     r"|(?a:\b(?:sku|ledger|items?|products?|merchandise)\b)", re.I)
_CLAUSE = re.compile(
    r"[,，。.!！?？;；]+|(?:但(?:是)?|不过|然而|而是|另外|此外)|\b(?:but|however|instead|whereas)\b"
    r"|(?:以及|并且|并|也|还|同时)(?=\s*(?:请|需要|要查|查一下|查一查))"
    r"|\n(?=\s*(?:请|要查|查一下|也要|还要|不|无|please\b|do not\b|don't\b|no need\b))", re.I,
)
_NEGATIVE = re.compile(
    r"不(?:再|用|必|想|需要|要|查|查询|看|列|返回|显示|获取|涉及|关心)|无需|无须|毋须|"
    r"(?<![分特个区差识辨离])别(?:再)?|忽略|跳过|省略|排除"
    r"|\b(?:no need(?: to| for)?|not interested in|without|skip|ignore|omit|exclude|rather than|except(?: for)?"
    r"|(?:do not|don't|not to)\s+(?:check|query|look up|retrieve|need|want|include|show|provide|track|fetch|report|"
    r"request|display|search|ask|mention|give)\b)", re.I,
)
_DIRECT_NO = re.compile(r"\b(?:not|no)\s+(?:the\s+)?$", re.I)
_RESTART = re.compile(r"请|务必|直接(?:查|告诉|给)|顺便|还是要|(?:也|还|另)要|\b(?:please|make sure to)\b", re.I)
_NEGATIVE_AFTER = re.compile(
    r"^[”\"’'」』\s]*(?:先|就|也|都|暂时|暂且|这次|今天|本次|可以|is\s+|are\s+)*\s*"
    r"(?:不(?:用|必|需要|要)\s*(?:查询?|看|列|显示|提供|跟踪|追踪)?|不(?:查询?|看|列)|"
    r"(?:无需|无须)\s*(?:查询?|看|列|显示|提供)?|别查|除外|not (?:needed|required|requested))"
    r"\s*(?:了|即可|就好|也行|for now|this time)?\s*$", re.I,
)
_LITERAL = re.compile(r"(?:品名|名称|描述|标题)(?:里|中)?(?:含|包含|带(?:有)?)(?:有)?\s*"
                      r"[“\"‘'「『][^”\"’'」』]+[”\"’'」』]")
_DOUBLE_NEGATIVE = re.compile(r"(?:别|不要)(?:忽略|跳过|省略)|(?:不能|不可)不查|"
                              r"\b(?:do not|don't)\s+(?:skip|ignore|omit|exclude)\b", re.I)
_RESTRICTION = re.compile(r"^(?:(?:请|麻烦|帮我|this time|please)\s*)*(?:只|仅|only\b|just\b)", re.I)
_LIST_JOIN = re.compile(r"\s*(?:、|/|及(?:其)?|和(?:它的)?|与|以及|或|或者|并|and|or|plus|with)\s*", re.I)
_HISTORICAL_ETA = re.compile(
    r"(?:历史|过去|本地|保存的)\s*(?:ETA|预计到港(?:时间)?|船期)|(?:ETA|预计到港(?:时间)?|船期)\s*(?:历史|记录)"
    r"|\b(?:history of (?:the )?eta|eta history|(?:historical|saved|previous) eta(?: observations?)?)\b", re.I
)
_COMPARE_OR_CURRENT = re.compile(r"比较|对比|变动|变化|提前|推迟|延误|和最新|跟最新|与最新|刷新"
                                 r"|\b(?:compare|change|delay|refresh|with (?:the )?latest)\b", re.I)


def history_only_request(prompt, scope):
    """单独的本地历史请求不得变成外部刷新。"""
    text = unicodedata.normalize("NFKC", prompt)
    wanted = {"eta", "schedule"}
    if not (scope.requested & wanted) or scope.requested - wanted or not _HISTORICAL_ETA.search(text):
        return False
    for clause in _CLAUSE.split(text):
        for marker in _COMPARE_OR_CURRENT.finditer(clause):
            left, right = clause[:marker.start()], clause[marker.end():]
            negations = list(_NEGATIVE.finditer(left))
            denied = (negations and not _RESTART.search(left, negations[-1].end())) or _NEGATIVE_AFTER.match(right)
            if not denied:
                return False
    return True


@dataclass(frozen=True)
class QueryScope:
    requested: frozenset[str]
    excluded: frozenset[str]
    ledger_query: bool

    @property
    def requires_transport(self):
        return bool(self.requested)

    @property
    def allows_transport(self):
        return self.requires_transport or not (self.excluded or self.ledger_query)

    def displays(self, field):
        return field in self.requested or field not in self.excluded and "tracking" not in self.excluded


def query_scope(prompt, *, recorded_transport=False):
    """拆分主动请求和否定子句；读取台账字段时保留明确请求的字段。"""
    text = unicodedata.normalize("NFKC", prompt).replace("’", "'")
    text = _DOUBLE_NEGATIVE.sub("请查", _LITERAL.sub("", text))
    requested, excluded = set(), set()
    for raw in _CLAUSE.split(text):
        clause = raw.strip()
        terms = list(_TERMS.finditer(clause))
        denied_after = [False] * len(terms)
        for i in range(len(terms) - 1, -1, -1):
            right = clause[terms[i].end():]
            denied_after[i] = bool(_NEGATIVE_AFTER.match(right)) or (
                i + 1 < len(terms) and denied_after[i + 1]
                and bool(_LIST_JOIN.fullmatch(clause[terms[i].end():terms[i + 1].start()])))
        for i, term in enumerate(terms):
            left = clause[:term.start()]
            negations = list(_NEGATIVE.finditer(left))
            no_prefix = negations and not _RESTART.search(left, negations[-1].end())
            restriction = _RESTRICTION.search(left)
            only_ledger_here = bool(not recorded_transport and restriction and _LEDGER.search(left)
                                    and not _RESTART.search(left, restriction.end())
                                    and not re.search(r"(?:和(?:它的)?|与|及(?:其)?|以及|并|加上|"
                                                      r"\band\b|\bplus\b|\bwith\b)\s*$", left, re.I))
            denied = no_prefix or _DIRECT_NO.search(left) or denied_after[i] or only_ledger_here
            (excluded if denied else requested).add(term.lastgroup)
    return QueryScope(frozenset(requested), frozenset(excluded - requested), bool(_LEDGER.search(text)))
