"""按查询范围分派工具与引用，不把历史业务内容作为新问题的参数。"""

from dataclasses import dataclass
import re
import unicodedata

from agent_intent import history_only_request, query_scope


_STORE_TERM = r"门店|店铺|分店|网点|(?<=[几家个些])店"
_DIMENSIONS = {
    "stores": re.compile(_STORE_TERM + r"|\b(?:stores?|shops?|branches|branch|outlets?)\b", re.I),
    "contracts": re.compile(r"合同|发票|\b(?:contracts?|invoices?)\b", re.I),
    "containers": re.compile(r"集装箱|柜号|箱号|柜子|几柜|多少柜|\bcontainers?\b", re.I),
    "skus": re.compile(r"\bskus?\b|货号|品种数|商品种类", re.I | re.A),
    "rows": re.compile(r"行数|记录数|记录行|明细行|\b(?:rows?|records?)\b|(?:几|多少)(?:条|笔|行)记录", re.I),
}
_COUNT = re.compile(r"多少|几(?:个|家|份|票|张|柜|箱|只|艘|条|笔|种|行|款)|个数|总数|去重"
                    r"|\b(?:how many|count|number of|distinct|unique)\b", re.I)
_LIST = re.compile(r"有(?:哪[几些]|什么)|列(?:出|举|一下)|名单|列表|清单"
                   r"|\b(?:list|which|what are|show me all)\b", re.I)
_SUMMARY = re.compile(r"汇总|总览|概览|统计|一览|\b(?:summary|summari[sz]e|overview|aggregate)\b", re.I)
_LEDGER_WORD = re.compile(r"台账|飞书(?:表|数据)|账册|记录|\b(?:ledger|records|spreadsheet)\b", re.I)
_LEDGER_REFERENT = re.compile(r"(?:这|那|该)(?:张|个|份|本)?\s*(?:台账|账册|表格|记录表)")
_WHOLE = re.compile(r"全(?:表|局|部台账|部记录)|整(?:个|张)(?:台账|表格|表|账册)|不分门店"
                    r"|\b(?:whole|entire|across all)\s+(?:the\s+)?(?:ledger|spreadsheet|records|stores)\b", re.I)
_REFERENCE = re.compile(r"刚才|上面|上述|前面(?:提到|查到)|同一(?:家|份|票|个)"
                        r"|(?:这|那)(?:些|几|一家|一票|一份|一柜|个|家|票|份|批|辆)"
                        r"|(?:这|那|该)(?:门店|合同|柜|批货|票货)|^(?:那么|那)\s*(?:请|也|还|预计|什么时候|商品|有|到|呢|ETA)"
                        r"|\b(?:these|those|same|above|previous|earlier|continue|their|its)\b"
                        r"|^(?:and\s+)?(?:when will (?:it|they)|what about (?:it|them)|how about (?:it|them))\b"
                        r"|^and\s+(?:the\s+eta|what\s+is\s+(?:the\s+)?eta)\b", re.I)
_IDENTIFIER = re.compile(
    r"(?:合同(?:号)?|发票号|SKU|柜号|集装箱号|(?<![A-Za-z])(?:contract|invoice|container)(?![A-Za-z]))"
    r"\s*(?:为|[:#：]|no\.?\s*|number\s*)?\s*[‘’“”\"'「『]?"
    r"(?=[A-Z0-9_\-/]*\d)[A-Z0-9][A-Z0-9_\-/]{2,}", re.I | re.A,
)
_CONTAINER_ID = re.compile(r"(?<![A-Z0-9])[A-Z]{3,4}\d{6,8}(?![A-Z0-9])", re.I)
_STORE_GENERIC = re.compile(
    r"全部|所有|各(?:个|家)?|每(?:个|家)?|海外|国内|国外|国际|境外|境内|目的(?:地)?|"
    r"在册|有效|当前|现有|我们(?:的)?|我方(?:的)?|我的|本公司(?:的)?|全表|全局|整(?:张|个)(?:表格|表|台账)|"
    r"台账(?:里|中|上|内)?|账册(?:里|中|上|内)?|"
    r"飞书(?:表格|表)?(?:里|中|上|内)?|已经|请|帮我|麻烦|告诉我|给我|我想知道|我想看|我需要|继续|接着|"
    r"统计|汇总|查询|查一下|查查|查|列一下|列出|列举|列|显示|看看|看|"
    r"总共|一共|共有|总计|目前|现在|到底|涵盖|覆盖|包含|记载|记录|涉及|登记(?:了)?|有|多少|哪(?:几|些)?|几|什么|数量|"
    r"分别|一下|这|那|该|上面|上述|刚才|前面|些|个|家|在|的|把|再|按|和|与|及|\s|\d+"
)
_STORE_LABEL = re.compile(_STORE_TERM)
_STORE_NAMED = re.compile(r"(?:门店|店铺|分店|网点|store|branch|outlet)\s*(?:名(?:称)?(?:为|是)?|叫|named\b|called\b|[:：])\s*\S", re.I)
_EN_NAMED_STORE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\s+(?i:store|branch|shop|outlet)\b")
_EN_GENERIC = frozenset({"all", "our", "the", "which", "what", "how", "many", "overseas", "foreign",
                         "international", "listed", "current", "registered", "ledger", "show", "list", "any"})
_BOX_LIST = re.compile(r"柜号|集装箱号|有(?:多少|几[个只]?|哪[几些])(?:个|只)?(?:柜(?:子)?|集装箱)"
                        r"|(?:柜(?:子)?|集装箱)(?:都)?有哪些|\b(?:container\s+(?:ids?|numbers?)|which containers)\b", re.I)
_ITEM_LIST = re.compile(r"商品|货品|产品|物料|(?:装|装载)(?:了|有)(?:什么|啥)"
                         r"|\b(?:sku|items?|products?|merchandise)\b", re.I)

_VESSELS = re.compile(r"船舶|船只|船名|\b(?:ships?|vessels?|vessel names?)\b", re.I)
_SOURCE_TOPIC = re.compile(r"数据源|(?:已|正|新|现|当前)?导入(?:的)?(?:了)?(?:哪[些几]|什么|两[份张]|[一几]?[份张个])?\s*(?:表|文件|数据)"
                           r"|(?:连[接过]|上传)(?:了)?(?:哪[些几]|什么|两[份张]|[一几]?[份张个])?\s*(?:表|文件|数据)"
                           r"|\b(?:data sources?|(?:uploaded|imported|connected) (?:files?|sheets?|sources?))\b", re.I)
_SOURCE_STATE = re.compile(r"已经|已(?:成功)?|状态|现(?:在|有)|目前|当前|本工作区|正常|生效|识别|检测|核实|确认|"
                           r"(?:有|是)(?:什么|哪[几些])|\b(?:connected|imported|uploaded|existing|active|current(?:ly)?|verified|status|check)\b", re.I)
_SOURCE_CONFIRM = re.compile(r"核实|确认|核对|检查|有没有(?:连|导入)|是否(?:已经|已|能|可|有|连|导)"
                             r"|(?:连[接上]|导入|生效|可读)(?:了)?吗|\b(?:verify|confirm|check|are .*connected|is .*loaded)\b", re.I)
_SOURCE_CONCEPT = re.compile(r"(?:什么叫|什么是|如何(?:配置|导入|接入|连接|上传)|怎么(?:配置|导入|接入|连接|上传))\s*(?:数据源|表格|文件)"
                             r"|支持(?:哪[几些]|什么)(?:类型|种类|格式)?(?:的)?数据源"
                             r"|\b(?:what is a|what kind of|which types of|how (?:to|(?:do|can) I) (?:upload|import|connect|configure))\b", re.I)
_WORKSPACE_ALL = re.compile(r"(?:全部|所有|全(?:表|部台账)|整张(?:表格|台账)|(?:当前|现有)(?:台账|工作区|库存)|"
                            r"(?:我|我们|本公司)(?:名下|已有|拥有|的|自己)(?:的)?(?:柜|集装箱|运输))"
                            r"|\b(?:all|our|my|every|workspace|roster)\b", re.I)
_ENUMERATE = re.compile(r"分别(?:是|叫|为)|都(?:是|叫)(?:什么|哪些?)|编号|(?:显示|给我|看看)(?:一下)?"
                        r"\s*(?:全部|所有)?\s*(?:柜号|集装箱号)|\b(?:ids?|identifiers?|numbers?|names?|show|enumerate)\b", re.I)
_INVENTORY_ANCHOR = re.compile(r"^(?:然后|接着|那(?:么)?|并且|以及|再)?\s*(?:都)?(?:有)?(?:哪些|哪几个|分别)"
                               r"|^(?:and\s+)?(?:which ones|what (?:ids|numbers|names)|where (?:are|do) they)\b", re.I)
_LIVE_POSITION = re.compile(
    r"船位|船舶(?:实时)?位置|船只(?:实时)?位置|船舶(?:的)?AIS|AIS(?:的)?(?:定位|位置)"
    r"|\b(?:(?:vessel|ship) (?:position|location)|ais (?:fix|position|location)|where are (?:all |my |our |these )?(?:vessels|ships))\b",
    re.I,
)
_CARGO_TERM = re.compile(r"(?:这|那)(?:些|一批|批)?(?:柜|集装箱|货)|\b(?:cargo|shipments?|boxes?)\b", re.I)
_STORED_ONLY = re.compile(
    r"(?:只|仅)(?:从|按|用|看|查|读取|列出)?\s*(?:本地|台账|上传的表|表格(?:里|中)?|文件(?:里|中)?|表内|表里)"
    r"|(?:台账|表格|文件)(?:中|里|上|内)(?:的)?(?:记录|已存|填写|填报|原有|保存)"
    r"|(?:不(?:要|用|必|需要)|无需|别)(?:再)?(?:查|访问|刷新|使用)?\s*(?:实时|外部|Safecube|Sandbox)"
    r"|\b(?:as recorded in|only (?:use|check|list|show|read)(?: the)? (?:local|saved|imported|spreadsheet)|"
    r"(?:don.t|do not|no need to) (?:fetch|refresh|check|use) (?:live|external|safecube|sandbox))\b", re.I)
_PUBLIC_SCOPE = re.compile(r"全球|世界(?:上|各地)|行业(?:内|平均)|通常|一般|(?:定义|含义|怎么定义)"
                            r"|最多(?:能|可)?(?:显示|列出|导入)|支持(?:导入|显示)(?:多少|几)"
                            r"|\b(?:maximum|can (?:OceanPilot|this app) (?:display|show|import))\b"
                            r"|\b(?:globally|worldwide|in general|definition|meaning|the world|in the industry)\b", re.I)

_STORE_SUFFIX = r"(?:门店|店铺|分店|网点|store|branch|shop|outlet)"
_STORE_SUFFIX_AT_END = re.compile(r"\s*" + _STORE_SUFFIX + r"$", re.I)
_STORE_NAME_BOUNDARY = re.compile(
    r"(?:^|[\s，,。；;、！？!?：“”‘’\"'「『（(]|(?:查询|查一下|查查|查|给我|帮我|"
    r"列出|列一下|列|查看|看看|看|展示|显示|关于|对于|到|在|问|那|和|或|及))$"
)


@dataclass(frozen=True)
class TurnRouting:
    mode: str
    summary_fields: frozenset[str]
    explicit_object: bool
    cabinet_list: bool
    ledger_only: bool
    # Independent from the legacy ledger mode: only a capability-aware tool session applies it.
    workspace_intent: str | None = None
    inventory_output: str | None = None

    @property
    def uses_history(self):
        return self.mode == "followup"


def _named_object(text):
    if _IDENTIFIER.search(text) or _CONTAINER_ID.search(text) or _STORE_NAMED.search(text):
        return True
    for m in _EN_NAMED_STORE.finditer(text):
        if any(word.casefold() not in _EN_GENERIC for word in m[1].split()):
            return True
    # 门店前面的专名是过滤条件；统计数量词、地理类别和礼貌语不是对象名。
    for m in _STORE_LABEL.finditer(text):
        prefix = re.split(r"[，,。；;、！？!?\n：:]", text[:m.start()])[-1][-42:]
        prefix = _WHOLE.sub("", prefix)
        sources = list(_LEDGER_WORD.finditer(prefix))
        if sources:
            prefix = re.sub(r"^[里中内上](?:边|面)?", "", prefix[sources[-1].end():])
        candidate = _STORE_GENERIC.sub("", prefix).strip("“”‘’\"'「『」』（）()")
        if candidate and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9_.·\-]{1,30}", candidate):
            return True
    return False


def route_turn(prompt, *, paging_reference=False, inventory_reference=False, followup_hint=False):
    text = unicodedata.normalize("NFKC", prompt)
    dimensions = frozenset(name for name, pattern in _DIMENSIONS.items() if pattern.search(text))
    explicit = _named_object(text)
    referential = bool(_REFERENCE.search(_LEDGER_REFERENT.sub("", text)) or paging_reference) and not explicit
    count = bool(_COUNT.search(text) or any(
        re.match(r"\s*(?:的)?\s*(?:数量|数目)", text[m.end():])
        for dimension in dimensions for m in _DIMENSIONS[dimension].finditer(text)
    ))
    list_stores = "stores" in dimensions and bool(_LIST.search(text))
    overview = bool(_SUMMARY.search(text) and (_LEDGER_WORD.search(text) or dimensions))
    global_stats = bool((dimensions and (count or list_stores) or overview)
                        and (not explicit and not referential or _WHOLE.search(text) and not explicit))
    # “台账统计”无维度时由工具返回全部统计；纯门店列表仅呈现门店维度。
    mode = "global_summary" if global_stats else "followup" if referential else "object"
    cabinet_list = bool(_BOX_LIST.search(text) and not _ITEM_LIST.search(text) and not _CONTAINER_ID.search(text))
    workspace_intent, inventory_output, workspace_fields = _workspace_route(
        text, dimensions, explicit=explicit, referential=referential, count=count,
        overview=overview, paging=paging_reference, inventory_reference=inventory_reference,
        followup_hint=followup_hint,
    )
    return TurnRouting(
        mode, workspace_fields or (dimensions if global_stats else frozenset()), explicit,
        cabinet_list, bool(global_stats or cabinet_list or _ITEM_LIST.search(text)
                           or dimensions.intersection({"stores", "contracts"})),
        workspace_intent, inventory_output,
    )


def _workspace_route(text, dimensions, *, explicit, referential, count, overview, paging,
                     inventory_reference, followup_hint):
    """Select a scope, never infer an identifier or derive facts from words in the prompt.

    Bound references only inherit a previously verified, *whole-workspace inventory*.
    A named object and item paging retain their existing narrower scope.
    """
    no_match = (None, None, frozenset())
    if explicit or paging or _PUBLIC_SCOPE.search(text):
        return no_match

    recorded_only = bool(_STORED_ONLY.search(text))
    scope = query_scope(text, recorded_transport=recorded_only)
    transport = scope.requested
    list_requested = bool(_LIST.search(text) or _ENUMERATE.search(text))
    has_container = "containers" in dimensions
    has_vessel = bool(_VESSELS.search(text))
    has_items = bool(_ITEM_LIST.search(text))
    linked = bool(inventory_reference and not dimensions & {"stores", "contracts"} and
                  (referential or followup_hint or _INVENTORY_ANCHOR.search(text)))
    whole = bool(_WHOLE.search(text) or _WORKSPACE_ALL.search(text))
    # Merely writing a source's name or saying how to upload isn't a factual state query.
    source_status = bool(_SOURCE_TOPIC.search(text) and (_SOURCE_STATE.search(text) or list_requested)
                         and not _SOURCE_CONCEPT.search(text))
    # Source names in a setup clause (e.g. "I imported a product ledger") are
    # not a request to query goods. Recognize an explicit confirmation of source
    # state within its own clause, without treating every upload mention as one.
    source_check = any(_SOURCE_TOPIC.search(clause) and _SOURCE_CONFIRM.search(clause)
                       for clause in re.split(r"[,，。;；!?！？\n]", text))
    if source_status and (source_check or not (has_items or has_vessel or (has_container and (count or transport)))):
        return ("sources", None, frozenset({"sources"}))

    # The existing "vessel" query scope includes a stored vessel name. It is not
    # external tracking unless the turn requests another transport fact.
    live_position = bool(_LIVE_POSITION.search(text) and "vessel" not in scope.excluded)
    external = transport - {"vessel"}
    if live_position and not recorded_only:
        external |= {"vessel"}
    if history_only_request(text, scope) or "schedule" in external:
        return no_match  # Schedule/history needs its existing task-specific tool, not current tracking.
    if recorded_only and external & {"eta", "status"} and (
        linked or (has_container and (whole or list_requested))
    ) and not has_items:
        return ("inventory", "list", frozenset(external & {"eta", "status"} |
                                                ({"vessels"} if has_vessel else set())))
    if external and (linked or (whole and (has_container or (has_vessel and live_position) or _CARGO_TERM.search(text)))):
        return ("inventory_transport", None, frozenset())
    if has_items and not external and (linked or (has_container and whole)):
        return ("inventory_products", None, frozenset())

    if referential and not linked and not whole:
        return no_match
    fields = set()
    if has_vessel and ((list_requested or count or overview) and not external):
        fields.add("vessels")
    if has_container and not external and not has_items and (count or list_requested or overview):
        fields.add("containers")
    if linked and not fields and not external and not has_items and list_requested:
        # "...and what are their IDs?" after inventory. No previous ID is used.
        fields.add("containers")
    if fields:
        # Don't intercept a general ledger summary that includes other dimensions.
        if dimensions - {"containers"}:
            return no_match
        output = "list" if list_requested else "count" if count else "summary"
        return ("inventory", output, frozenset(fields))
    return no_match


def ground_store_argument(prompt, value, references=()):
    """仅恢复用户写过或本轮追问已核实的通用门店后缀；不做台账近似匹配。"""
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized or _STORE_SUFFIX_AT_END.search(normalized):
        return value
    text = unicodedata.normalize("NFKC", prompt)
    pattern = re.compile(re.escape(normalized) + r"\s*" + _STORE_SUFFIX, re.I)
    literal = {}
    for match in pattern.finditer(text):
        if len(match[0]) <= 120 and _STORE_NAME_BOUNDARY.search(text[:match.start()]):
            literal.setdefault(match[0].casefold(), match[0])
    if len(literal) == 1:
        return next(iter(literal.values()))
    if literal:
        return value
    verified = {}
    for ref in references:
        store = ref.get("arguments", {}).get("store")
        if isinstance(store, str):
            actual = unicodedata.normalize("NFKC", store)
            if _STORE_SUFFIX_AT_END.sub("", actual).casefold() == normalized.casefold():
                verified.setdefault(actual.casefold(), store)
    return next(iter(verified.values())) if len(verified) == 1 else value
