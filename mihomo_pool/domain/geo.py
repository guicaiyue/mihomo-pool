"""国家/地区纯派生（M1-2）：国家码折叠、展示名、大圆距离。

全部是纯变换：不读文件/环境，不取时钟。表是只读映射（`MappingProxyType`），
`mihomo_mgr` 直接再导出同名符号，旧调用点的类型语义（只读查询）不变。
"""
from math import asin, cos, radians, sin, sqrt
from types import MappingProxyType

# 国家/地区质心（粗，够用来估 RTT）。节点名字里通常带地区前缀（AE-slow、JP-fiber…），
# 拿不到实测地理时用它兜底；键是两位码，值是该国大致中心点。
COUNTRY_CENTROID = MappingProxyType({
    "AE": (24.0, 54.0), "AR": (-34.0, -64.0), "AT": (47.5, 14.5), "AU": (-25.0, 134.0),
    "BE": (50.8, 4.5), "BG": (42.7, 25.5), "BO": (-17.0, -65.0), "BR": (-10.0, -55.0),
    "CA": (56.0, -106.0), "CH": (46.8, 8.2), "CL": (-33.0, -70.0), "CN": (35.0, 105.0),
    "CO": (4.0, -73.0), "CZ": (49.8, 15.5), "DE": (51.0, 10.0), "DK": (56.0, 10.0),
    "EE": (58.6, 25.0), "EG": (27.0, 30.0), "ES": (40.0, -4.0), "FI": (64.0, 26.0),
    "FR": (46.0, 2.0), "GB": (54.0, -2.0), "GE": (42.0, 43.5), "GR": (39.0, 22.0),
    "HK": (22.3, 114.2), "HR": (45.1, 15.2), "HU": (47.0, 19.5), "ID": (-2.0, 118.0),
    "IE": (53.0, -8.0), "IL": (31.5, 34.9), "IN": (21.0, 78.0), "IR": (32.0, 53.0),
    "IT": (42.8, 12.5), "JP": (36.2, 138.3), "KE": (0.0, 37.9), "KH": (12.6, 104.9),
    "KR": (36.5, 127.9), "KZ": (48.0, 67.0), "LA": (19.9, 102.5), "LK": (7.9, 80.8),
    "LT": (55.2, 23.9), "LU": (49.8, 6.1), "LV": (56.9, 24.6), "MA": (32.0, -6.0),
    "MD": (47.4, 28.4), "MM": (19.8, 96.1), "MN": (46.9, 103.8), "MX": (23.6, -102.6),
    "MY": (4.2, 102.0), "NG": (9.1, 8.7), "NL": (52.2, 5.3), "NO": (61.0, 8.5),
    "NP": (28.4, 84.1), "NZ": (-41.0, 174.0), "PA": (8.5, -80.8), "PE": (-10.0, -76.0),
    "PH": (12.9, 121.8), "PK": (30.4, 69.3), "PL": (52.0, 19.4), "PT": (39.6, -8.0),
    "PY": (-23.4, -58.4), "QA": (25.3, 51.2), "RO": (45.9, 24.9), "RS": (44.0, 21.0),
    "RU": (61.5, 105.0), "SA": (24.0, 45.0), "SE": (62.0, 15.0), "SG": (1.35, 103.8),
    "SI": (46.1, 14.8), "SK": (48.7, 19.7), "TH": (15.0, 101.0), "TR": (39.0, 35.0),
    "TW": (23.7, 121.0), "UA": (49.0, 32.0), "US": (39.0, -98.0), "UY": (-33.0, -56.0),
    "UZ": (41.4, 64.6), "VE": (8.0, -66.0), "VN": (16.0, 108.0), "ZA": (-29.0, 24.0),
})

# 国家分区的展示名。键必须和 COUNTRY_CENTROID 一致：节点能算出地理位置才谈得上
# 「这个国家」，两张表各写各的会造出「能分区但估不出 RTT」的幽灵国家。
COUNTRY_LABELS = MappingProxyType({
    "AE": "阿联酋", "AR": "阿根廷", "AT": "奥地利", "AU": "澳大利亚", "BE": "比利时",
    "BG": "保加利亚", "BO": "玻利维亚", "BR": "巴西", "CA": "加拿大", "CH": "瑞士",
    "CL": "智利", "CN": "中国", "CO": "哥伦比亚", "CZ": "捷克", "DE": "德国",
    "DK": "丹麦", "EE": "爱沙尼亚", "EG": "埃及", "ES": "西班牙", "FI": "芬兰",
    "FR": "法国", "GB": "英国", "GE": "格鲁吉亚", "GR": "希腊", "HK": "香港",
    "HR": "克罗地亚", "HU": "匈牙利", "ID": "印度尼西亚", "IE": "爱尔兰", "IL": "以色列",
    "IN": "印度", "IR": "伊朗", "IT": "意大利", "JP": "日本", "KE": "肯尼亚",
    "KH": "柬埔寨", "KR": "韩国", "KZ": "哈萨克斯坦", "LA": "老挝", "LK": "斯里兰卡",
    "LT": "立陶宛", "LU": "卢森堡", "LV": "拉脱维亚", "MA": "摩洛哥", "MD": "摩尔多瓦",
    "MM": "缅甸", "MN": "蒙古", "MX": "墨西哥", "MY": "马来西亚", "NG": "尼日利亚",
    "NL": "荷兰", "NO": "挪威", "NP": "尼泊尔", "NZ": "新西兰", "PA": "巴拿马",
    "PE": "秘鲁", "PH": "菲律宾", "PK": "巴基斯坦", "PL": "波兰", "PT": "葡萄牙",
    "PY": "巴拉圭", "QA": "卡塔尔", "RO": "罗马尼亚", "RS": "塞尔维亚", "RU": "俄罗斯",
    "SA": "沙特阿拉伯", "SE": "瑞典", "SG": "新加坡", "SI": "斯洛文尼亚", "SK": "斯洛伐克",
    "TH": "泰国", "TR": "土耳其", "TW": "台湾", "UA": "乌克兰", "US": "美国",
    "UY": "乌拉圭", "UZ": "乌兹别克斯坦", "VE": "委内瑞拉", "VN": "越南", "ZA": "南非",
})

# 纯度探测走 ip-api，它给的是英文全名（Hong Kong / Japan / United States），
# 而名字兜底给的是两位码（HK）——不折成同一套键，同一个国家会被拆成两个分区。
COUNTRY_NAME_CODES = MappingProxyType({
    "hong kong": "HK", "hongkong": "HK", "hong kong sar": "HK",
    "japan": "JP", "singapore": "SG", "taiwan": "TW", "china": "CN",
    "mainland china": "CN", "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "united states": "US", "united states of america": "US", "usa": "US",
    "united kingdom": "GB", "great britain": "GB", "england": "GB", "uk": "GB",
    "russia": "RU", "russian federation": "RU", "ukraine": "UA",
    "netherlands": "NL", "the netherlands": "NL", "germany": "DE", "france": "FR",
    "italy": "IT", "spain": "ES", "portugal": "PT", "switzerland": "CH",
    "austria": "AT", "belgium": "BE", "denmark": "DK", "sweden": "SE",
    "norway": "NO", "finland": "FI", "poland": "PL", "czechia": "CZ",
    "czech republic": "CZ", "slovakia": "SK", "slovenia": "SI", "hungary": "HU",
    "romania": "RO", "bulgaria": "BG", "greece": "GR", "croatia": "HR",
    "serbia": "RS", "estonia": "EE", "latvia": "LV", "lithuania": "LT",
    "luxembourg": "LU", "ireland": "IE", "georgia": "GE", "moldova": "MD",
    "canada": "CA", "mexico": "MX", "brazil": "BR", "argentina": "AR",
    "chile": "CL", "colombia": "CO", "peru": "PE", "venezuela": "VE",
    "uruguay": "UY", "paraguay": "PY", "bolivia": "BO", "panama": "PA",
    "australia": "AU", "new zealand": "NZ", "india": "IN", "indonesia": "ID",
    "malaysia": "MY", "thailand": "TH", "vietnam": "VN", "viet nam": "VN",
    "philippines": "PH", "turkey": "TR", "turkiye": "TR", "türkiye": "TR",
    "israel": "IL", "united arab emirates": "AE", "uae": "AE", "qatar": "QA",
    "saudi arabia": "SA", "egypt": "EG", "morocco": "MA", "nigeria": "NG",
    "kenya": "KE", "south africa": "ZA", "uzbekistan": "UZ", "kazakhstan": "KZ",
    "nepal": "NP", "pakistan": "PK", "sri lanka": "LK", "cambodia": "KH",
    "laos": "LA", "mongolia": "MN", "myanmar": "MM", "iran": "IR",
})


def haversine_km(a, b):
    """两点大圆距离（km）。a/b 都是 (lat, lon)。"""
    lat1, lon1 = radians(a[0]), radians(a[1])
    lat2, lon2 = radians(b[0]), radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(min(1.0, h)))


def name_region_hint(name):
    """从节点名里猜地区码：`AE-slow`、`JP-Tokyo-h-…`、`HK-Central-h-…` 都取头两段。"""
    token = str(name or "").strip()
    if not token:
        return ""
    head = token.split("-")[0].split("_")[0].strip().upper()
    return head if head in COUNTRY_CENTROID else ""


def _label_code(raw):
    """中文展示名 → 两位码；同一展示名重复出现时取**最后**一次（与原 dict 推导一致）。"""
    found = ""
    for code, label in COUNTRY_LABELS.items():
        if label == raw:
            found = code
    return found


def country_code(name, info=None):
    """节点属于哪个国家（两位码，空串 = 算不出）。

    实测出口国家优先、名字里的地区码兜底。三种写法都要折成同一把键：ip-api 给英文
    全名（Hong Kong）、ipapi.is 给两位码、面板/节点名给中文名或两位码。不折的话同一个
    国家会被拆成两个分区，端口也就白白多占一个。
    """
    raw = str((info or {}).get("country") or "").strip() if isinstance(info, dict) else ""
    if raw:
        key = raw.lower()
        if key in COUNTRY_NAME_CODES:
            return COUNTRY_NAME_CODES[key]
        label_code = _label_code(raw)
        if label_code:
            return label_code
        head = raw.upper()
        if head in COUNTRY_CENTROID:
            return head
    return name_region_hint(name)


def country_label(code):
    """国家码 → 中文展示名；不认识的原样返回（两位码总比空白强）。"""
    code = str(code or "").upper()
    return COUNTRY_LABELS.get(code) or code
