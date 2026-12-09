#!/usr/bin/env python3
"""
天书奇谈 (Tianshu) 本地模拟服务器
- HTTP 服务 (默认 8080): 静态文件 + 自动映射根目录 MD5 资源 SWF + 缺失资源安全占位
- 游戏服原生 TCP (默认 7800): 支持 Flash Policy 文件 + 二进制协议
- 游戏服 WebSocket (默认 7801): 供浏览器版 Ruffle 通过 socketProxy 直连

零第三方依赖，仅使用 Python 3 标准库。
"""

import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import mimetypes
import os
import socketserver
import struct
import threading
import time
import urllib.parse
import zlib

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROLES_FILE = os.path.join(BASE_DIR, "local_roles.json")

# 根目录 MD5 SWF 到客户端请求路径的精确映射
MD5_RESOURCE_MAP = {
    "update/i18n/zh_CN/Resource.swf": "3214012f2e9668a0875e45e821ee9334.swf",
    "update/i18n/zh_CN/Resource1.swf": "2f4e956264e53a9e833a3339602698c0.swf",
    "update/i18n/zh_CN/Resource2.swf": "d1365f719359e3586db58bf51b336465.swf",
    "update/i18n/zh_CN/effect.swf": "c907c8afc096bdf6bcc104925c25cf8e.swf",
    "update/i18n/zh_CN/Lang.swf": "121660ce9e959fcec67bfaec60d079c3.swf",
    "update/i18n/zh_CN/Banner.swf": "97b026c2b57a869e81f93ba58c850839.swf",
    "update/i18n/zh_CN/LoginResource.swf": "744c83cf0f69514474f7f237919f2477.swf",
    "update/SmallMap.swf": "65a8465c8697c78d8b424c2fc77b2190.swf",
    "update/ItemIcon0.swf": "9a15c7ce7790d5535ad7bf9338d4a719.swf",
    "update/ItemIcon1.swf": "0e6872f86fee670aeb4f429ffa6f4d76.swf",
    "update/PortraitIcon.swf": "21c4a4a1d0a7fb78d0e80247015fe94e.swf",
    "update/SkillIcon.swf": "ec53fc64dc9d7954e9cdb4b329f0edd5.swf",
    "update/GameWorld.swf": "3f7abb8c8ffffcdc3cffbeefa8417820.swf",
    "update/IME_zh_CN.swf": "6d5bab74c81b67024a9fa9507058eb43.swf",
    "IME_zh_CN.swf": "6d5bab74c81b67024a9fa9507058eb43.swf",
}


def _u30(v: int) -> bytes:
    v &= 0xFFFFFFFF
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _swf_tag(tag_type: int, payload: bytes) -> bytes:
    length = len(payload)
    if length < 63:
        return struct.pack("<H", (tag_type << 6) | length) + payload
    return struct.pack("<HI", (tag_type << 6) | 63, length) + payload


_STUB_SWF_CACHE = {}


def build_stub_movieclip_swf(class_name: str = "StubAsset", draw_avatar: bool = False) -> bytes:
    """构造合法 AS3 SWF，其文档类继承 MovieClip 并提供 createInstance():MovieClip"""
    cache_key = (class_name, draw_avatar)
    if cache_key in _STUB_SWF_CACHE:
        return _STUB_SWF_CACHE[cache_key]

    ints = [0xFFFFFF, 0x3399FF, 0xFFD2A6, 0x222222]
    strings = [
        "",               # 1
        "flash.display",  # 2
        "MovieClip",      # 3
        class_name,       # 4
        "createInstance", # 5
        "Object",         # 6
        "graphics",       # 7
        "beginFill",      # 8
        "drawCircle",     # 9
        "drawRoundRect",  # 10
        "endFill",        # 11
        "lineStyle",      # 12
    ]
    namespaces = [
        (0x16, 1),  # 1: ""
        (0x16, 2),  # 2: "flash.display"
        (0x18, 4),  # 3: protected <class_name>
    ]
    multinames = [
        (0x07, 1, 4),   # 1: :<class_name>
        (0x07, 2, 3),   # 2: flash.display:MovieClip
        (0x07, 1, 5),   # 3: :createInstance
        (0x07, 1, 6),   # 4: :Object
        (0x07, 1, 7),   # 5: :graphics
        (0x07, 1, 8),   # 6: :beginFill
        (0x07, 1, 9),   # 7: :drawCircle
        (0x07, 1, 10),  # 8: :drawRoundRect
        (0x07, 1, 11),  # 9: :endFill
        (0x07, 1, 12),  # 10: :lineStyle
    ]

    abc = bytearray()
    abc.extend(struct.pack("<HH", 16, 46))
    abc.extend(_u30(len(ints) + 1))
    for iv in ints:
        abc.extend(_u30(iv))
    abc.extend(_u30(0))  # uints
    abc.extend(_u30(0))  # doubles
    abc.extend(_u30(len(strings) + 1))
    for s in strings:
        sb = s.encode("utf-8")
        abc.extend(_u30(len(sb)) + sb)
    abc.extend(_u30(len(namespaces) + 1))
    for kind, sidx in namespaces:
        abc.append(kind)
        abc.extend(_u30(sidx))
    abc.extend(_u30(0))  # ns_sets
    abc.extend(_u30(len(multinames) + 1))
    for kind, ns_i, name_i in multinames:
        abc.append(kind)
        abc.extend(_u30(ns_i))
        abc.extend(_u30(name_i))

    methods = [
        (0, 0, []),  # M0: iinit
        (0, 0, []),  # M1: cinit
        (0, 2, []),  # M2: createInstance():MovieClip
        (0, 0, []),  # M3: script init
    ]
    abc.extend(_u30(len(methods)))
    for param_cnt, ret_type, param_types in methods:
        abc.extend(_u30(param_cnt))
        abc.extend(_u30(ret_type))
        for pt in param_types:
            abc.extend(_u30(pt))
        abc.extend(_u30(0))
        abc.append(0)

    abc.extend(_u30(0))  # metadata

    # 1 class
    abc.extend(_u30(1))
    abc.extend(_u30(1))  # name = MN[1]
    abc.extend(_u30(2))  # super = MN[2]
    abc.append(0x08)     # dynamic + protectedNs
    abc.extend(_u30(3))  # protectedNs
    abc.extend(_u30(0))  # interfaces
    abc.extend(_u30(0))  # iinit = M0
    abc.extend(_u30(1))  # 1 trait
    abc.extend(_u30(3))  # name = MN[3] (:createInstance)
    abc.append(0x01)     # Trait_Method
    abc.extend(_u30(0))  # disp_id
    abc.extend(_u30(2))  # method = M2

    abc.extend(_u30(1))  # cinit = M1
    abc.extend(_u30(0))  # static traits

    # 1 script
    abc.extend(_u30(1))
    abc.extend(_u30(3))  # init = M3
    abc.extend(_u30(1))  # 1 trait
    abc.extend(_u30(1))  # MN[1]
    abc.append(0x04)     # Trait_Class
    abc.extend(_u30(1))  # slot_id
    abc.extend(_u30(0))  # classi = 0

    m0_code = bytes([0xD0, 0x30, 0xD0, 0x49, 0x00, 0x47])
    m1_code = bytes([0xD0, 0x30, 0x47])

    m2 = bytearray([0xD0, 0x30])
    m2.append(0x5D); m2.extend(_u30(2))
    m2.append(0x4A); m2.extend(_u30(2)); m2.extend(_u30(0))
    m2.append(0xD5)
    if draw_avatar:
        m2.append(0xD1)
        m2.append(0x66); m2.extend(_u30(5))
        m2.append(0xD6)
        # Feet shadow
        m2.append(0xD2)
        m2.append(0x2D); m2.extend(_u30(4))
        m2.append(0x4F); m2.extend(_u30(6)); m2.extend(_u30(1))
        m2.append(0xD2)
        m2.extend([0x24, 0, 0x24, 0, 0x24, 12])
        m2.append(0x4F); m2.extend(_u30(7)); m2.extend(_u30(3))
        m2.append(0xD2)
        m2.append(0x4F); m2.extend(_u30(9)); m2.extend(_u30(0))
        # Body
        m2.append(0xD2)
        m2.extend([0x24, 2, 0x2D]); m2.extend(_u30(1))
        m2.append(0x4F); m2.extend(_u30(10)); m2.extend(_u30(2))
        m2.append(0xD2)
        m2.append(0x2D); m2.extend(_u30(2))
        m2.append(0x4F); m2.extend(_u30(6)); m2.extend(_u30(1))
        m2.append(0xD2)
        m2.extend([0x24, 256 - 11, 0x24, 256 - 48, 0x24, 22, 0x24, 38, 0x24, 10])
        m2.append(0x4F); m2.extend(_u30(8)); m2.extend(_u30(5))
        m2.append(0xD2)
        m2.append(0x4F); m2.extend(_u30(9)); m2.extend(_u30(0))
        # Head
        m2.append(0xD2)
        m2.append(0x2D); m2.extend(_u30(3))
        m2.append(0x4F); m2.extend(_u30(6)); m2.extend(_u30(1))
        m2.append(0xD2)
        m2.extend([0x24, 0, 0x24, 256 - 58, 0x24, 11])
        m2.append(0x4F); m2.extend(_u30(7)); m2.extend(_u30(3))
        m2.append(0xD2)
        m2.append(0x4F); m2.extend(_u30(9)); m2.extend(_u30(0))
    m2.append(0xD1)
    m2.append(0x48)
    m2_code = bytes(m2)

    m3 = bytearray([0xD0, 0x30, 0x65, 0x00])
    m3.append(0x60); m3.extend(_u30(4))
    m3.append(0x30)
    m3.append(0x60); m3.extend(_u30(2))
    m3.append(0x30)
    m3.append(0x60); m3.extend(_u30(2))
    m3.append(0x58); m3.extend(_u30(0))
    m3.extend([0x1D, 0x1D])
    m3.append(0x68); m3.extend(_u30(1))
    m3.append(0x47)
    m3_code = bytes(m3)

    bodies = [
        (0, 2, 1, 1, 2, m0_code),
        (1, 1, 1, 1, 2, m1_code),
        (2, 8, 3, 1, 2, m2_code),
        (3, 4, 1, 1, 4, m3_code),
    ]
    abc.extend(_u30(len(bodies)))
    for midx, max_stack, local_cnt, init_sd, max_sd, code in bodies:
        abc.extend(_u30(midx))
        abc.extend(_u30(max_stack))
        abc.extend(_u30(local_cnt))
        abc.extend(_u30(init_sd))
        abc.extend(_u30(max_sd))
        abc.extend(_u30(len(code)))
        abc.extend(code)
        abc.extend(_u30(0))
        abc.extend(_u30(0))

    cname_bytes = class_name.encode("ascii") + b"\x00"
    body = bytearray()
    body.append(0x00)
    body.extend(struct.pack("<HH", 0x1800, 1))
    body.extend(_swf_tag(69, struct.pack("<I", 0x08)))
    body.extend(_swf_tag(82, struct.pack("<I", 1) + cname_bytes + bytes(abc)))
    body.extend(_swf_tag(76, struct.pack("<HH", 1, 0) + cname_bytes))
    body.extend(_swf_tag(1, b""))
    body.extend(_swf_tag(0, b""))

    total_len = 8 + len(body)
    data = b"FWS" + bytes([10]) + struct.pack("<I", total_len) + bytes(body)
    _STUB_SWF_CACHE[cache_key] = data
    return data


def build_facemap_stub_swf() -> bytes:
    """构造 FaceMap.swf 占位 SWF，提供 faceMap / faceBitmapArr / faceArr 属性"""
    strings = [
        "", "flash.display", "MovieClip", "FaceMapStub", "Object",
        "faceMap", "faceBitmapArr", "faceArr",
    ]
    namespaces = [(0x16, 1), (0x16, 2), (0x18, 4)]
    multinames = [
        (0x07, 1, 4),  # 1: :FaceMapStub
        (0x07, 2, 3),  # 2: flash.display:MovieClip
        (0x07, 1, 5),  # 3: :Object
        (0x07, 1, 6),  # 4: :faceMap
        (0x07, 1, 7),  # 5: :faceBitmapArr
        (0x07, 1, 8),  # 6: :faceArr
    ]
    abc = bytearray()
    abc.extend(struct.pack("<HH", 16, 46))
    abc.extend(_u30(0) + _u30(0) + _u30(0))
    abc.extend(_u30(len(strings) + 1))
    for s in strings:
        sb = s.encode("utf-8")
        abc.extend(_u30(len(sb)) + sb)
    abc.extend(_u30(len(namespaces) + 1))
    for kind, sidx in namespaces:
        abc.append(kind); abc.extend(_u30(sidx))
    abc.extend(_u30(0))
    abc.extend(_u30(len(multinames) + 1))
    for kind, ns_i, name_i in multinames:
        abc.append(kind); abc.extend(_u30(ns_i)); abc.extend(_u30(name_i))

    abc.extend(_u30(3))
    for _ in range(3):
        abc.extend(bytes([0, 0, 0, 0]))
    abc.extend(_u30(0))

    abc.extend(_u30(1))
    abc.extend(_u30(1) + _u30(2) + bytes([0x08]) + _u30(3) + _u30(0) + _u30(0))
    abc.extend(_u30(0))
    abc.extend(_u30(1) + _u30(0))

    abc.extend(_u30(1))
    abc.extend(_u30(2) + _u30(1))
    abc.extend(_u30(1) + bytes([0x04]) + _u30(1) + _u30(0))

    m0 = bytearray([0xD0, 0x30, 0xD0, 0x49, 0x00])
    m0.extend([0xD0, 0x56, 0x00, 0x61]); m0.extend(_u30(4))  # this.faceMap = []
    m0.extend([0xD0, 0x56, 0x00, 0x61]); m0.extend(_u30(5))  # this.faceBitmapArr = []
    m0.extend([0xD0, 0x56, 0x00, 0x61]); m0.extend(_u30(6))  # this.faceArr = []
    m0.append(0x47)
    m1 = bytes([0xD0, 0x30, 0x47])
    m2 = bytearray([0xD0, 0x30, 0x65, 0x00])
    m2.append(0x60); m2.extend(_u30(3)); m2.append(0x30)
    m2.append(0x60); m2.extend(_u30(2)); m2.append(0x30)
    m2.append(0x60); m2.extend(_u30(2))
    m2.append(0x58); m2.extend(_u30(0))
    m2.extend([0x1D, 0x1D, 0x68]); m2.extend(_u30(1)); m2.append(0x47)

    abc.extend(_u30(3))
    for midx, ms, lc, isd, msd, code in [
        (0, 4, 1, 1, 2, bytes(m0)),
        (1, 1, 1, 1, 2, m1),
        (2, 4, 1, 1, 4, bytes(m2)),
    ]:
        abc.extend(
            _u30(midx) + _u30(ms) + _u30(lc) + _u30(isd) + _u30(msd)
            + _u30(len(code)) + code + _u30(0) + _u30(0)
        )

    cname = b"FaceMapStub\x00"
    body = bytearray([0x00]) + struct.pack("<HH", 0x1800, 1)
    body.extend(_swf_tag(69, struct.pack("<I", 0x08)))
    body.extend(_swf_tag(82, struct.pack("<I", 1) + cname + bytes(abc)))
    body.extend(_swf_tag(76, struct.pack("<HH", 1, 0) + cname))
    body.extend(_swf_tag(1, b"") + _swf_tag(0, b""))
    return b"FWS" + bytes([10]) + struct.pack("<I", 8 + len(body)) + bytes(body)


FACEMAP_STUB_SWF = build_facemap_stub_swf()

# 1x1 透明 PNG
EMPTY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------------------
# 二进制封包读写工具 (Big-Endian)
# ---------------------------------------------------------------------------
class PacketWriter:
    def __init__(self, msg_type: int):
        self.msg_type = msg_type
        self.buf = bytearray()

    def write_byte(self, v: int):
        self.buf.extend(struct.pack(">b", int(v)))

    def write_short(self, v: int):
        self.buf.extend(struct.pack(">h", int(v)))

    def write_ushort(self, v: int):
        self.buf.extend(struct.pack(">H", int(v) & 0xFFFF))

    def write_int(self, v: int):
        self.buf.extend(struct.pack(">i", int(v)))

    def write_uint(self, v: int):
        self.buf.extend(struct.pack(">I", int(v) & 0xFFFFFFFF))

    def write_string(self, s: str):
        raw = (s or "").encode("utf-8")
        self.buf.extend(struct.pack(">H", len(raw)))
        self.buf.extend(raw)

    def write_raw(self, data: bytes):
        self.buf.extend(data)

    def build(self) -> bytes:
        total_len = 4 + len(self.buf)
        return struct.pack(">Hh", total_len, self.msg_type) + bytes(self.buf)


class PacketReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def read_short(self) -> int:
        v = struct.unpack_from(">h", self.data, self.pos)[0]
        self.pos += 2
        return v

    def read_int(self) -> int:
        v = struct.unpack_from(">i", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_string(self) -> str:
        ln = struct.unpack_from(">H", self.data, self.pos)[0]
        self.pos += 2
        s = self.data[self.pos : self.pos + ln].decode("utf-8", errors="replace")
        self.pos += ln
        return s


# ---------------------------------------------------------------------------
# 协议常量 (来自 GameWorld.swf net._20b67ff6d86442b20819a3cd48bfc603)
# ---------------------------------------------------------------------------
CS_USER_PASS = 0
CS_USER_TOKEN = 1
CS_ENTER_SERVER = 2
CS_GET_IMAGECODE = 3
CS_USER_PASS_IMAGE = 4
CS_USER_PASS_IMAGE_FORCE = 5
CS_USER_TOKEN2 = 6
CS_XIAONEI_TOKEN = 7
CS_USER_COOKIE = 8
CS_SELECT_ROLE = 10
CS_LIST_ROLE_TMPL = 11
CS_CREATE_ROLE = 12
CS_ROLE_MOVE = 20
CS_CHAT_MSG = 41
CS_CLIENT_PING = 66
CS_ENTER_MAP = 71
CS_LIST_SERVER = 90
CS_SWITCH_SERVER = 91
CS_LOGOUT = 92
CS_ROLE_DEL = 105
CS_SWITCH_ROLE = 170
CS_ROLE_MOVE2 = 193

SC_OPERATE_FAIL = 0
SC_ACCOUNT_INFO = 1
SC_ROLE_TMPL_LIST = 10
SC_ROLE_INFO_LIST = 12
SC_ROLE_INFO = 20
SC_ROLE_START_POINT = 22
SC_ROLE_MOVE = 23
SC_CHAT_MESSAGE = 40
SC_SYSTEM_MESSAGE = 41
SC_MAP_DATA2 = 60
SC_SERVER_PING = 83
SC_SWITCH_MAP = 85
SC_LOGOUT_OK = 104
SC_SERVER_TIME = 192
SC_CLIENT_TOKEN = 200
SC_GAMESERVER_LIST = 201
SC_USER_INFO = 229


# ---------------------------------------------------------------------------
# 角色数据 & 模板
# ---------------------------------------------------------------------------
ROLE_TEMPLATES = [
    {
        "tmplId": 1,
        "sex": "男",
        "job": "剑客",
        "jobId": 0,
        "portraitImg": "100000",
        "bodyImg": "100000",
        "desc": "以剑入道，身法飘逸，攻守兼备。",
        "strong": 28,
        "intellect": 14,
        "vitality": 24,
        "belief": 15,
        "agile": 22,
    },
    {
        "tmplId": 2,
        "sex": "女",
        "job": "剑客",
        "jobId": 0,
        "portraitImg": "101000",
        "bodyImg": "101000",
        "desc": "剑气如虹，灵动迅捷，善制敌于先机。",
        "strong": 26,
        "intellect": 15,
        "vitality": 22,
        "belief": 16,
        "agile": 24,
    },
    {
        "tmplId": 3,
        "sex": "男",
        "job": "术士",
        "jobId": 4,
        "portraitImg": "102000",
        "bodyImg": "102000",
        "desc": "通晓五行法术，远程群攻威力惊人。",
        "strong": 12,
        "intellect": 30,
        "vitality": 18,
        "belief": 24,
        "agile": 18,
    },
    {
        "tmplId": 4,
        "sex": "女",
        "job": "术士",
        "jobId": 4,
        "portraitImg": "103000",
        "bodyImg": "103000",
        "desc": "灵力深厚，控场与元素爆发兼长。",
        "strong": 12,
        "intellect": 30,
        "vitality": 18,
        "belief": 25,
        "agile": 17,
    },
    {
        "tmplId": 5,
        "sex": "男",
        "job": "修真",
        "jobId": 6,
        "portraitImg": "104000",
        "bodyImg": "104000",
        "desc": "济世悬壶，擅长治疗与团队增益。",
        "strong": 15,
        "intellect": 26,
        "vitality": 22,
        "belief": 28,
        "agile": 15,
    },
    {
        "tmplId": 6,
        "sex": "女",
        "job": "修真",
        "jobId": 6,
        "portraitImg": "105000",
        "bodyImg": "105000",
        "desc": "妙手回春，以柔克刚。",
        "strong": 14,
        "intellect": 26,
        "vitality": 22,
        "belief": 29,
        "agile": 15,
    },
    {
        "tmplId": 7,
        "sex": "男",
        "job": "侠客",
        "jobId": 2,
        "portraitImg": "106000",
        "bodyImg": "106000",
        "desc": "刚猛无匹，体魄强健，近战冲锋之王。",
        "strong": 30,
        "intellect": 10,
        "vitality": 30,
        "belief": 12,
        "agile": 16,
    },
    {
        "tmplId": 8,
        "sex": "女",
        "job": "侠客",
        "jobId": 2,
        "portraitImg": "107000",
        "bodyImg": "107000",
        "desc": "英姿飒爽，攻防兼备。",
        "strong": 29,
        "intellect": 11,
        "vitality": 29,
        "belief": 13,
        "agile": 18,
    },
]

# (map_name, map_img, tile_w, tile_h, tile_rows, tile_cols, grid_rows, grid_cols, spawn_x, spawn_y)
# 注: spawn_x / spawn_y 为像素坐标 (Map 180=2800x2100, Map 146/145=1800x1350)
MAPS = {
    180: ("高清主城", 180, 200, 150, 14, 14, 210, 70, 1200, 900),
    146: ("清风古镇", 146, 200, 150, 9, 9, 135, 45, 900, 650),
    145: ("碧水幽谷", 145, 200, 150, 9, 9, 135, 45, 1200, 650),
    1001: ("灵昌城", 1001, 200, 150, 10, 10, 150, 50, 800, 600),
    1002: ("三界关", 1002, 200, 150, 10, 10, 150, 50, 800, 600),
    1003: ("古道村", 1003, 200, 150, 10, 10, 150, 50, 800, 600),
    1004: ("黑松林", 1004, 200, 150, 10, 10, 150, 50, 800, 600),
    1005: ("坠龙城", 1005, 200, 150, 10, 10, 150, 50, 800, 600),
    1006: ("伏魔山", 1006, 200, 150, 10, 10, 150, 50, 800, 600),
}

DEFAULT_MAP_ID = 180


def get_map_meta(map_id: int):
    return MAPS.get(map_id, (f"天书地图 {map_id}", map_id, 200, 150, 10, 10, 150, 50, 800, 600))


def load_roles_db() -> dict:
    if os.path.exists(ROLES_FILE):
        try:
            with open(ROLES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_roles_db(db: dict):
    try:
        with open(ROLES_FILE, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WARN] 保存角色数据失败: {e}")


ROLES_DB = load_roles_db()
ROLES_LOCK = threading.Lock()


def get_account_roles(username: str) -> list:
    key = username or "test"
    with ROLES_LOCK:
        if key not in ROLES_DB:
            ROLES_DB[key] = [
                {
                    "cid": 10001,
                    "name": f"{key}少侠",
                    "sex": "男",
                    "job": "剑客",
                    "jobId": 0,
                    "level": 30,
                    "portraitImg": "100000",
                    "bodyImg": "100000",
                    "nick": "初入天书",
                    "hp": 1800,
                    "mp": 960,
                    "strong": 65,
                    "intellect": 30,
                    "vitality": 58,
                    "belief": 32,
                    "agile": 48,
                    "attackPhy": 260,
                    "defensePhy": 180,
                    "speed": 95,
                    "spirit": 120,
                    "restore": 80,
                    "honorTitle": "本地测试先锋",
                    "mapId": DEFAULT_MAP_ID,
                    "x": 1200,
                    "y": 900,
                }
            ]
            save_roles_db(ROLES_DB)
        return ROLES_DB[key]


# ---------------------------------------------------------------------------
# 协议构造器
# ---------------------------------------------------------------------------
def build_account_info(account_id: int, username: str) -> bytes:
    w = PacketWriter(SC_ACCOUNT_INFO)
    w.write_int(account_id)
    w.write_string(username)
    w.write_string("")
    w.write_short(0)  # ACCOUNT_TYPE = 0 (普通账号，避免触发 Facebook iframe)
    w.write_short(0)  # PASSPORT_INFO
    return w.build()


def build_user_info(passport_id: int, username: str) -> bytes:
    w = PacketWriter(SC_USER_INFO)
    w.write_int(passport_id)
    w.write_string(username)
    return w.build()


def build_client_token(token: str) -> bytes:
    w = PacketWriter(SC_CLIENT_TOKEN)
    w.write_string(token)
    return w.build()


def build_gameserver_list(tcp_port: int) -> bytes:
    servers = [
        ("1", "本地单机一区 - 灵昌城", "127.0.0.1", str(tcp_port), 4),  # 4 = SERVER_RECOMMEND
        ("2", "本地单机二区 - 三界关", "127.0.0.1", str(tcp_port), 2),  # 2 = SERVER_NORMAL
    ]
    w = PacketWriter(SC_GAMESERVER_LIST)
    w.write_int(len(servers))
    for sid, name, ip, ports, state in servers:
        w.write_string(sid)
        w.write_string(name)
        w.write_string(ip)
        w.write_string(ports)
        w.write_int(state)
    return w.build()


def build_role_info_list(roles: list) -> bytes:
    w = PacketWriter(SC_ROLE_INFO_LIST)
    w.write_short(len(roles))
    for r in roles:
        w.write_int(r["cid"])
        w.write_string(r["name"])
        w.write_string(r.get("sex", "男"))
        w.write_string(r.get("job", "剑客"))
        w.write_int(r.get("level", 1))
        w.write_string(r.get("portraitImg", "100000"))
        w.write_string(r.get("bodyImg", "100000"))
        w.write_string("")  # unused slot 13
        w.write_string(r.get("nick", ""))
        w.write_int(r.get("hp", 500))
        w.write_int(r.get("mp", 300))
        w.write_int(r.get("strong", 20))
        w.write_int(r.get("intellect", 20))
        w.write_int(r.get("vitality", 20))
        w.write_int(r.get("belief", 20))
        w.write_int(r.get("agile", 20))
        w.write_int(r.get("attackPhy", 100))
        w.write_int(r.get("defensePhy", 80))
        w.write_int(r.get("speed", 50))
        w.write_int(r.get("spirit", 50))
        w.write_int(r.get("restore", 50))
        w.write_string(r.get("honorTitle", ""))
        w.write_short(0)  # status: 0 = 正常, 1 = 删除中
    return w.build()


def build_role_tmpl_list() -> bytes:
    w = PacketWriter(SC_ROLE_TMPL_LIST)
    w.write_short(len(ROLE_TEMPLATES))
    for t in ROLE_TEMPLATES:
        w.write_short(t["tmplId"])
        w.write_string(t["sex"])
        w.write_string(t["job"])
        w.write_string(t["portraitImg"])
        w.write_string(t["bodyImg"])
        w.write_string("")  # slot 10
        w.write_string(t["desc"])
        w.write_int(t["strong"])
        w.write_int(t["intellect"])
        w.write_int(t["vitality"])
        w.write_int(t["belief"])
        w.write_int(t["agile"])
    return w.build()


def build_role_info(role: dict, passport_id: int) -> bytes:
    """严格对应 GameWorld.swf receiveRoleInfo (9876) -> readRoleInfo (9897) 的 111 + 7 字段"""
    w = PacketWriter(SC_ROLE_INFO)
    # --- readRoleInfo (111 fields) ---
    w.write_int(role["cid"])                         # 1. cid
    w.write_int(role.get("x", 20))                   # 2. x
    w.write_int(role.get("y", 40))                   # 3. y
    w.write_string(role["name"])                     # 4. name
    w.write_string(role.get("nick", "初入天书"))      # 5. nickName
    w.write_string("")                               # 6. party
    w.write_int(100)                                 # 7. repution
    w.write_string(role.get("sex", "男"))            # 8. sex
    w.write_string(role.get("job", "剑客"))          # 9. job
    job_id = role.get("jobId", 0)
    w.write_short(job_id if job_id in (0, 2, 4, 6) else 0)  # 10. jobId (0/2/4/6)
    w.write_int(99999)                               # 11. coin
    w.write_int(99999)                               # 12. money
    w.write_string("12500")                          # 13. expCur
    w.write_string("50000")                          # 14. expMax
    w.write_short(role.get("level", 30))             # 15. level
    w.write_int(role.get("hp", 1800))                # 16. hpCur
    w.write_int(role.get("hp", 1800))                # 17. hpMax
    w.write_int(role.get("mp", 960))                 # 18. mpCur
    w.write_int(role.get("mp", 960))                 # 19. mpMax
    w.write_int(100)                                 # 20. spCur
    w.write_int(100)                                 # 21. spMax
    w.write_int(888888)                              # 22. silver
    w.write_int(666666)                              # 23. silverNote
    w.write_int(9999)                                # 24. gold
    w.write_int(8888)                                # 25. goldNote
    w.write_int(1000)                                # 26. score
    w.write_short(0)                                 # 27. silverPay
    w.write_short(0)                                 # 28. goldPay
    w.write_int(role.get("strong", 65))              # 29. strong
    w.write_int(role.get("intellect", 30))           # 30. intellect
    w.write_int(role.get("vitality", 58))            # 31. vitality
    w.write_int(role.get("belief", 32))              # 32. belief
    w.write_int(role.get("agile", 48))               # 33. agile
    w.write_int(role.get("attackPhy", 260))          # 34. attack
    w.write_int(role.get("defensePhy", 180))         # 35. defense
    w.write_int(role.get("speed", 95))               # 36. speed
    w.write_int(role.get("spirit", 120))             # 37. spirit
    w.write_int(role.get("restore", 80))             # 38. restore
    w.write_string(role.get("portraitImg", "100000"))  # 39. portraitImage
    w.write_string(role.get("bodyImg", "100000"))    # 40. bodyImage
    w.write_string("")                               # 41. panelAvatar
    w.write_string("")                               # 42. weaponImage
    w.write_int(10)                                  # 43. leftPoint
    w.write_int(0)                                   # 44. channelMask
    w.write_int(0)                                   # 45. settingMask
    w.write_int(6)                                   # 46. petMax
    w.write_int(10)                                  # 47. restSkillPT
    w.write_int(5)                                   # 48. usedSkillPT
    for _ in range(11):                              # 49..59: iceDef..antiToic
        w.write_int(0)
    w.write_string(role.get("honorTitle", "本地测试先锋"))  # 60. honorTitle
    for _ in range(9):                               # 61..69: heartBonus..confuseHeart
        w.write_int(0)
    w.write_int(0)                                   # 70. chestOpenCount
    w.write_int(30)                                  # 71. hpAlert
    w.write_int(30)                                  # 72. mpAlert
    w.write_int(30)                                  # 73. petHpAlert
    w.write_int(30)                                  # 74. petMpAlert
    w.write_int(0)                                   # 75. isPayUser
    w.write_int(100)                                 # 76. phyHit
    w.write_int(15)                                  # 77. phyBang
    w.write_int(10)                                  # 78. phyJook
    w.write_int(180)                                 # 79. magicAttack
    w.write_int(150)                                 # 80. magicDef
    w.write_int(100)                                 # 81. magicHit
    w.write_int(10)                                  # 82. magicBang
    w.write_int(10)                                  # 83. magicJook
    w.write_int(36)                                  # 84. currStoreNum
    w.write_int(0)                                   # 85. state
    w.write_string("")                               # 86. suitImg
    w.write_short(0)                                 # 87. hasSetLock
    w.write_int(100)                                 # 88. popularity
    w.write_string("")                               # 89. designation
    w.write_int(0)                                   # 90. spiritual
    w.write_int(3)                                   # 91. ridePetMax
    w.write_string("")                               # 92. ridePetImg
    w.write_short(0)                                 # 93. ridepetVariation
    for _ in range(6):                               # 94..99: ESSENCE..DU_LEVEL
        w.write_int(0)
    w.write_string("")                               # 100. wingsImg
    w.write_int(0)                                   # 101. isHideWing
    w.write_int(0)                                   # 102. showsuit
    w.write_string("")                               # 103. showencircle
    w.write_int(100)                                 # 104. vigour_Cur
    w.write_int(100)                                 # 105. vigour_Max
    w.write_string("")                               # 106. newVipImg
    w.write_string("")                               # 107. medalImg
    w.write_string("")                               # 108. immortalImg
    w.write_int(0)                                   # 109. isScriptChange
    w.write_string("")                               # 110. scriptChangeImg
    w.write_int(0)                                   # 111. daren

    # --- receiveRoleInfo trailing 7 fields ---
    w.write_short(0)                                 # 1. ripeFateOpened
    w.write_short(0)                                 # 2. petChestNum
    w.write_int(passport_id)                         # 3. PLAYER_PASSPORTID
    w.write_int(1)                                   # 4. PLAYER_REGIONID
    w.write_int(1)                                   # 5. PLAYER_SERVER_SID
    w.write_string("1")                              # 6. PLAYER_SERVER_ID
    w.write_short(0)                                 # 7. reserved
    return w.build()


def build_server_time() -> bytes:
    ms = int(time.time() * 1000)
    hi = (ms >> 32) & 0xFFFFFFFF
    lo = ms & 0xFFFFFFFF
    w = PacketWriter(SC_SERVER_TIME)
    w.write_uint(hi)
    w.write_uint(lo)
    return w.build()


def build_switch_map(map_id: int, map_name: str, map_img: int) -> bytes:
    w = PacketWriter(SC_SWITCH_MAP)
    w.write_int(map_id)
    w.write_string(map_name)
    w.write_int(0)
    w.write_int(0)
    w.write_int(map_img)
    return w.build()


def build_map_data2(map_id: int) -> bytes:
    map_name, map_img, tile_w, tile_h, tile_rows, tile_cols, grid_rows, grid_cols, _, _ = get_map_meta(map_id)
    rp_w, rp_h = 40, 20
    # 1 表示可通行，0 表示阻挡
    grid = bytes([1] * (grid_rows * grid_cols))
    compressed = zlib.compress(grid)

    w = PacketWriter(SC_MAP_DATA2)
    w.write_short(map_id)
    w.write_string(map_name)
    w.write_short(map_img)
    w.write_short(tile_w)
    w.write_short(tile_h)
    w.write_short(tile_rows)
    w.write_short(tile_cols)
    w.write_short(rp_w)
    w.write_short(rp_h)
    w.write_short(grid_rows)
    w.write_short(grid_cols)
    w.write_int(0)  # mapMark
    w.write_short(0)  # soundId
    w.write_int(len(compressed))
    w.write_raw(compressed)
    return w.build()


def build_role_start_point(x: int, y: int) -> bytes:
    w = PacketWriter(SC_ROLE_START_POINT)
    w.write_short(x)
    w.write_short(y)
    return w.build()


def build_system_message(text: str, msg_type: int = 0) -> bytes:
    w = PacketWriter(SC_SYSTEM_MESSAGE)
    w.write_int(msg_type)
    w.write_string(text)
    return w.build()


def build_chat_message(channel: int, sender_id: int, sender_name: str, text: str, level: int = 30) -> bytes:
    w = PacketWriter(SC_CHAT_MESSAGE)
    w.write_int(channel)
    w.write_int(sender_id)
    w.write_string(sender_name)
    w.write_int(0)  # targetId
    w.write_string("")  # targetName
    w.write_string(text)
    w.write_int(0)  # flag
    w.write_int(level)
    return w.build()


def build_role_move(cid: int, x: int, y: int) -> bytes:
    w = PacketWriter(SC_ROLE_MOVE)
    w.write_int(cid)
    w.write_short(x)
    w.write_short(y)
    return w.build()


# ---------------------------------------------------------------------------
# 会话状态机 (供 TCP 和 WebSocket 共用)
# ---------------------------------------------------------------------------
SESSIONS_BY_TOKEN = {}  # token -> username


class GameSession:
    def __init__(self, send_cb, peer: str, tcp_port: int):
        self.send_cb = send_cb
        self.peer = peer
        self.tcp_port = tcp_port
        self.buf = bytearray()
        self.username = "test"
        self.passport_id = 10001
        self.token = ""
        self.current_role = None

    async def send(self, data: bytes):
        await self.send_cb(data)

    async def feed(self, chunk: bytes) -> bool:
        """喂入原始字节流；返回 False 表示应关闭连接（如策略文件请求完毕）"""
        self.buf.extend(chunk)

        # 处理 Flash Socket 策略请求 (<policy-file-request/>\x00)
        if self.buf.startswith(b"<policy-file-request/>"):
            nul = self.buf.find(b"\x00")
            if nul != -1:
                policy = (
                    '<?xml version="1.0"?>'
                    '<cross-domain-policy>'
                    '<allow-access-from domain="*" to-ports="*"/>'
                    '</cross-domain-policy>\x00'
                ).encode("utf-8")
                print(f"[POLICY] {self.peer} 请求跨域策略，已放行")
                await self.send(policy)
                del self.buf[: nul + 1]
                if not self.buf:
                    return False

        # 循环解析完整二进制包: uint16 totalLen + int16 msgType + payload [+ int32 seq if 20 <= msgType < 2000]
        while len(self.buf) >= 4:
            total_len = struct.unpack_from(">H", self.buf, 0)[0]
            if total_len < 4:
                print(f"[GAME] {self.peer} 收到异常包长 {total_len}，清空缓冲")
                self.buf.clear()
                break
            if len(self.buf) < total_len:
                break
            packet = bytes(self.buf[:total_len])
            del self.buf[:total_len]

            msg_type = struct.unpack_from(">h", packet, 2)[0]
            body = packet[4:]
            if 20 <= msg_type < 2000 and len(body) >= 4:
                body = body[:-4]  # 剥离客户端附加的 4 字节递增序号 messageNum

            await self.handle_packet(msg_type, PacketReader(body))
        return True

    async def handle_packet(self, msg_type: int, r: PacketReader):
        if msg_type in (CS_USER_PASS, CS_USER_PASS_IMAGE, CS_USER_PASS_IMAGE_FORCE):
            username = r.read_string() if r.remaining >= 2 else "test"
            _password = r.read_string() if r.remaining >= 2 else ""
            self.username = username.strip() or "test"
            self.passport_id = 10000 + (abs(hash(self.username)) % 89999)
            self.token = hashlib.md5(f"{self.username}:{time.time()}".encode()).hexdigest()
            SESSIONS_BY_TOKEN[self.token] = self.username
            print(f"[LOGIN] {self.peer} 账号登录成功: user={self.username}")
            await self.send(build_account_info(self.passport_id, self.username))
            await self.send(build_user_info(self.passport_id, self.username))
            await self.send(build_client_token(self.token))
            await self.send(build_gameserver_list(self.tcp_port))

        elif msg_type in (CS_USER_COOKIE, CS_XIAONEI_TOKEN):
            self.username = "test"
            self.token = hashlib.md5(f"{self.username}:{time.time()}".encode()).hexdigest()
            SESSIONS_BY_TOKEN[self.token] = self.username
            print(f"[LOGIN] {self.peer} Cookie/Token 登录: user={self.username}")
            await self.send(build_account_info(self.passport_id, self.username))
            await self.send(build_user_info(self.passport_id, self.username))
            await self.send(build_client_token(self.token))
            await self.send(build_gameserver_list(self.tcp_port))

        elif msg_type in (CS_USER_TOKEN, CS_USER_TOKEN2, CS_ENTER_SERVER):
            token = r.read_string() if r.remaining >= 2 else ""
            self.token = token
            self.username = SESSIONS_BY_TOKEN.get(token, self.username or "test")
            roles = get_account_roles(self.username)
            print(f"[GAME] {self.peer} 进入选角: user={self.username}, roles={len(roles)}")
            await self.send(build_role_info_list(roles))

        elif msg_type == CS_LIST_ROLE_TMPL:
            print(f"[GAME] {self.peer} 请求职业模板列表")
            await self.send(build_role_tmpl_list())

        elif msg_type == CS_CREATE_ROLE:
            tmpl_id = r.read_short()
            name = r.read_string().strip() or "天书侠客"
            tmpl = next((t for t in ROLE_TEMPLATES if t["tmplId"] == tmpl_id), ROLE_TEMPLATES[0])
            roles = get_account_roles(self.username)
            with ROLES_LOCK:
                new_cid = max((x["cid"] for x in roles), default=10000) + 1
                new_role = {
                    "cid": new_cid,
                    "name": name,
                    "sex": tmpl["sex"],
                    "job": tmpl["job"],
                    "jobId": tmpl["jobId"],
                    "level": 1,
                    "portraitImg": tmpl["portraitImg"],
                    "bodyImg": tmpl["bodyImg"],
                    "nick": "初出茅庐",
                    "hp": 600,
                    "mp": 320,
                    "strong": tmpl["strong"],
                    "intellect": tmpl["intellect"],
                    "vitality": tmpl["vitality"],
                    "belief": tmpl["belief"],
                    "agile": tmpl["agile"],
                    "attackPhy": 95,
                    "defensePhy": 65,
                    "speed": 55,
                    "spirit": 60,
                    "restore": 40,
                    "honorTitle": "新晋少侠",
                    "mapId": DEFAULT_MAP_ID,
                    "x": 1200,
                    "y": 900,
                }
                roles.append(new_role)
                save_roles_db(ROLES_DB)
            print(f"[GAME] {self.peer} 创建角色: {name} ({tmpl['job']}/{tmpl['sex']}) cid={new_cid}")
            await self.send(build_role_info_list(roles))

        elif msg_type == CS_ROLE_DEL:
            cid = r.read_int() if r.remaining >= 4 else -1
            roles = get_account_roles(self.username)
            with ROLES_LOCK:
                roles[:] = [x for x in roles if x["cid"] != cid]
                save_roles_db(ROLES_DB)
            print(f"[GAME] {self.peer} 删除角色 cid={cid}")
            await self.send(build_role_info_list(roles))

        elif msg_type == CS_SELECT_ROLE:
            cid = r.read_int() if r.remaining >= 4 else 10001
            roles = get_account_roles(self.username)
            role = next((x for x in roles if x["cid"] == cid), roles[0] if roles else None)
            if not role:
                await self.send(build_role_tmpl_list())
                return
            self.current_role = role
            map_id = role.get("mapId", DEFAULT_MAP_ID)
            map_name, map_img, _, _, _, _, _, _, def_x, def_y = get_map_meta(map_id)
            print(f"[GAME] {self.peer} 进入游戏: role={role['name']} (cid={role['cid']}) -> {map_name}({map_id})")
            await self.send(build_role_info(role, self.passport_id))
            await self.send(build_server_time())
            await self.send(build_switch_map(map_id, map_name, map_img))
            await self.send(build_map_data2(map_id))
            await self.send(build_role_start_point(role.get("x", def_x), role.get("y", def_y)))

        elif msg_type == CS_ENTER_MAP:
            print(f"[GAME] {self.peer} 确认进入地图")
            await self.send(
                build_system_message(
                    "欢迎进入天书奇谈本地模拟服！当前为高清地图，输入 /help 查看命令（如 /map 180、146、145、1001）。"
                )
            )

        elif msg_type == CS_ROLE_MOVE2:
            if r.remaining >= 16:
                _t_hi = r.read_int()
                _t_lo = r.read_int()
                _map_id = r.read_int()
                x = r.read_short()
                y = r.read_short()
                if self.current_role:
                    self.current_role["x"] = x
                    self.current_role["y"] = y
                    print(f"[MOVE] {self.current_role['name']} -> ({x}, {y})")

        elif msg_type == CS_ROLE_MOVE:
            if r.remaining >= 4:
                x = r.read_short()
                y = r.read_short()
                if self.current_role:
                    self.current_role["x"] = x
                    self.current_role["y"] = y

        elif msg_type == CS_CHAT_MSG:
            channel = r.read_int() if r.remaining >= 4 else 0
            _target = r.read_int() if r.remaining >= 4 else 0
            text = r.read_string() if r.remaining >= 2 else ""
            role = self.current_role or {"cid": 10001, "name": self.username, "level": 30}
            print(f"[CHAT] [{channel}] {role['name']}: {text}")
            if text.startswith("/help"):
                await self.send(
                    build_system_message("本地命令: /map <ID> 切换地图(高清: 180/146/145, 其它: 1001~1006), /tp <x> <y> 传送")
                )
            elif text.startswith("/map "):
                try:
                    mid = int(text.split()[1])
                    mname, mimg, _, _, _, _, _, _, sx, sy = get_map_meta(mid)
                    role["mapId"] = mid
                    await self.send(build_switch_map(mid, mname, mimg))
                    await self.send(build_map_data2(mid))
                    await self.send(build_role_start_point(sx, sy))
                    await self.send(build_system_message(f"已切换到地图: {mname} (ID={mid})"))
                except Exception as e:
                    await self.send(build_system_message(f"切图失败: {e}"))
            elif text.startswith("/tp "):
                try:
                    parts = text.split()
                    tx, ty = int(parts[1]), int(parts[2])
                    await self.send(build_role_start_point(tx, ty))
                except Exception:
                    await self.send(build_system_message("用法: /tp <x> <y>"))
            else:
                await self.send(build_chat_message(channel, role["cid"], role["name"], text, role.get("level", 30)))

        elif msg_type == CS_LIST_SERVER:
            await self.send(build_gameserver_list(self.tcp_port))

        elif msg_type == CS_SWITCH_ROLE:
            roles = get_account_roles(self.username)
            await self.send(build_role_info_list(roles))

        elif msg_type == CS_LOGOUT:
            await self.send(PacketWriter(SC_LOGOUT_OK).build())

        elif msg_type == CS_CLIENT_PING:
            pass

        else:
            print(f"[UNHANDLED] {self.peer} msg_type={msg_type} len={r.remaining}")


# ---------------------------------------------------------------------------
# 原生 TCP 服务端 (Flash Player / Ruffle Desktop)
# ---------------------------------------------------------------------------
async def handle_tcp_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tcp_port: int):
    peer = f"tcp://{writer.get_extra_info('peername')}"
    print(f"[TCP] 连接建立: {peer}")

    async def send_cb(data: bytes):
        writer.write(data)
        await writer.drain()

    session = GameSession(send_cb, peer, tcp_port)
    try:
        while True:
            chunk = await reader.read(8192)
            if not chunk:
                break
            keep = await session.feed(chunk)
            if not keep:
                break
    except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
        pass
    except Exception as e:
        print(f"[TCP] {peer} 异常: {e}")
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        print(f"[TCP] 连接关闭: {peer}")


# ---------------------------------------------------------------------------
# 零依赖 RFC 6455 WebSocket 服务端 (Ruffle 网页版 socketProxy)
# ---------------------------------------------------------------------------
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_encode_frame(payload: bytes, opcode: int = 0x2) -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", length))
    return bytes(header) + payload


async def ws_read_frame(reader: asyncio.StreamReader):
    head = await reader.readexactly(2)
    b0, b1 = head[0], head[1]
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack(">H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    payload = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            payload[i] ^= mask_key[i & 3]
    return opcode, bytes(payload)


async def handle_ws_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tcp_port: int):
    peer = f"ws://{writer.get_extra_info('peername')}"
    try:
        raw_req = await reader.readuntil(b"\r\n\r\n")
    except Exception:
        writer.close()
        return

    lines = raw_req.decode("latin1").split("\r\n")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    ws_key = headers.get("sec-websocket-key")
    if not ws_key:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return

    accept = base64.b64encode(hashlib.sha1((ws_key + WS_MAGIC).encode()).digest()).decode()
    resp_lines = [
        "HTTP/1.1 101 Switching Protocols",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Accept: {accept}",
    ]
    if "sec-websocket-protocol" in headers:
        proto = headers["sec-websocket-protocol"].split(",")[0].strip()
        resp_lines.append(f"Sec-WebSocket-Protocol: {proto}")
    writer.write(("\r\n".join(resp_lines) + "\r\n\r\n").encode("latin1"))
    await writer.drain()
    print(f"[WS] 连接建立: {peer}")

    async def send_cb(data: bytes):
        writer.write(ws_encode_frame(data, opcode=0x2))
        await writer.drain()

    session = GameSession(send_cb, peer, tcp_port)
    try:
        while True:
            opcode, payload = await ws_read_frame(reader)
            if opcode == 0x8:  # Close
                writer.write(ws_encode_frame(b"", opcode=0x8))
                await writer.drain()
                break
            elif opcode == 0x9:  # Ping
                writer.write(ws_encode_frame(payload, opcode=0xA))
                await writer.drain()
            elif opcode in (0x1, 0x2, 0x0):  # Text / Binary / Continuation
                keep = await session.feed(payload)
                if not keep:
                    writer.write(ws_encode_frame(b"", opcode=0x8))
                    await writer.drain()
                    break
    except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
        pass
    except Exception as e:
        print(f"[WS] {peer} 异常: {e}")
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        print(f"[WS] 连接关闭: {peer}")


# ---------------------------------------------------------------------------
# HTTP 静态与智能资源路由服务
# ---------------------------------------------------------------------------
_PATCHED_GAMEWORLD_CACHE = None


def load_patched_gameworld(path: str) -> bytes:
    """将 GameWorld.swf 中加载高清地图/套装的 sendMapMessage 重定向到内置的 sendLocalMessage，
    使 Ruffle 无需跨 SWF LocalConnection 即可直接加载高清地图分块。不修改磁盘原文件。"""
    global _PATCHED_GAMEWORLD_CACHE
    if _PATCHED_GAMEWORLD_CACHE is not None:
        return _PATCHED_GAMEWORLD_CACHE
    with open(path, "rb") as f:
        data = f.read()
    # 精确替换 M[223]/M[226]/M[237]/M[240] 中的 callpropvoid sendMapMessage 1 (4fda1b01 -> 4fdb1b01)
    # 跳过 M[233] (destory: d1 4fda1b01)
    patched = data
    for prefix in (b"\xd2", b"\x62\x05", b"\xd3"):
        patched = patched.replace(prefix + b"\x4f\xda\x1b\x01", prefix + b"\x4f\xdb\x1b\x01")
    _PATCHED_GAMEWORLD_CACHE = patched
    return patched


class TianshuHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def log_message(self, fmt, *args):
        print(f"[HTTP] {self.address_string()} - {fmt % args}")

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        rel = urllib.parse.unquote(parsed.path).lstrip("/")
        if rel == "":
            rel = "index.html"

        # 0. 为 GameWorld.swf 启用内存热补丁（免 LocalConnection 直接加载高清地图）
        if rel in ("GameWorld.swf", "update/GameWorld.swf"):
            gw_path = os.path.join(BASE_DIR, "GameWorld.swf")
            if not os.path.isfile(gw_path):
                gw_path = os.path.join(BASE_DIR, MD5_RESOURCE_MAP["update/GameWorld.swf"])
            if os.path.isfile(gw_path):
                self._serve_bytes(load_patched_gameworld(gw_path), "application/x-shockwave-flash", no_cache=True)
                return

        # 1. 优先通过 MD5 精确映射返回原版资源 SWF
        if rel in MD5_RESOURCE_MAP:
            mapped_path = os.path.join(BASE_DIR, MD5_RESOURCE_MAP[rel])
            if os.path.isfile(mapped_path):
                self._serve_file(mapped_path, "application/x-shockwave-flash")
                return

        # 2. 若本地真实文件存在则正常提供
        local_path = os.path.normpath(os.path.join(BASE_DIR, rel))
        if local_path.startswith(BASE_DIR) and os.path.isfile(local_path):
            super().do_GET()
            return

        # 3. 缺失资源的智能占位，避免客户端 loadResourcePhase 遇到 404 永久卡死
        lower = rel.lower()
        if lower.endswith(".swf"):
            if lower.startswith("resource/map/"):
                # 缺失的地图分块返回 404，让客户端安全保留 SmallMap 底图
                super().do_GET()
                return
            if lower.endswith("facemap.swf"):
                print(f"[HTTP-STUB] 缺失 FaceMap -> 返回 FaceMap 占位 SWF: {rel}")
                self._serve_bytes(FACEMAP_STUB_SWF, "application/x-shockwave-flash", no_cache=True)
                return
            h = hashlib.md5(lower.encode("utf-8")).hexdigest()[:8]
            draw_avatar = lower.startswith("resource/char/")
            print(f"[HTTP-STUB] 缺失 SWF -> 返回动态 MovieClip 占位 (avatar={draw_avatar}): {rel}")
            stub = build_stub_movieclip_swf(f"StubAsset_{h}", draw_avatar=draw_avatar)
            self._serve_bytes(stub, "application/x-shockwave-flash", no_cache=True)
            return
        if lower.endswith(".xml"):
            print(f"[HTTP-STUB] 缺失 XML -> 返回空 XML 占位: {rel}")
            self._serve_bytes(b'<?xml version="1.0" encoding="utf-8"?><root/>', "application/xml")
            return
        if lower.endswith(".png"):
            self._serve_bytes(EMPTY_PNG_BYTES, "image/png")
            return

        super().do_GET()

    def _serve_file(self, path: str, content_type: str):
        with open(path, "rb") as f:
            data = f.read()
        self._serve_bytes(data, content_type)

    def _serve_bytes(self, data: bytes, content_type: str, no_cache: bool = False):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if no_cache:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_http_server(host: str, port: int):
    mimetypes.add_type("application/x-shockwave-flash", ".swf")
    httpd = ThreadingHTTPServer((host, port), TianshuHTTPHandler)
    print(f"[HTTP] 已启动: http://{host}:{port}/  (目录: {BASE_DIR})")
    httpd.serve_forever()


async def main_async(host: str, http_port: int, tcp_port: int, ws_port: int):
    t = threading.Thread(target=start_http_server, args=(host, http_port), daemon=True)
    t.start()

    tcp_server = await asyncio.start_server(
        lambda r, w: handle_tcp_client(r, w, tcp_port), host, tcp_port
    )
    ws_server = await asyncio.start_server(
        lambda r, w: handle_ws_client(r, w, tcp_port), host, ws_port
    )

    print(f"[TCP ] 游戏原生 Socket 已监听: {host}:{tcp_port}")
    print(f"[WS  ] Ruffle WebSocket 代理已监听: ws://{host}:{ws_port}")
    print("============================================================")
    print(f"浏览器访问: http://127.0.0.1:{http_port}/")
    print("任意输入账号和密码（例如 test / 123456）即可登录进入游戏！")
    print("============================================================")

    async with tcp_server, ws_server:
        await asyncio.gather(tcp_server.serve_forever(), ws_server.serve_forever())


def main():
    parser = argparse.ArgumentParser(description="天书奇谈本地模拟服务器")
    parser.add_argument("--host", default="0.0.0.0", help="绑定地址 (默认 0.0.0.0)")
    parser.add_argument("--http-port", type=int, default=8080, help="HTTP 端口 (默认 8080)")
    parser.add_argument("--tcp-port", type=int, default=7800, help="原生 TCP 游戏端口 (默认 7800)")
    parser.add_argument("--ws-port", type=int, default=7801, help="Ruffle WebSocket 代理端口 (默认 7801)")
    args = parser.parse_args()

    try:
        asyncio.run(main_async(args.host, args.http_port, args.tcp_port, args.ws_port))
    except KeyboardInterrupt:
        print("\n服务器已停止。")


if __name__ == "__main__":
    main()
