"""KiCad's own stroke font (newstroke), for printable ASCII: how wide a
text is and where its strokes run, as KiCad 10 measures and draws them.

kforge board labels needs both without KiCad: a reference label's box
(EDA_TEXT::GetTextBox, from FONT::StringBoundaryLimits) and the strokes of
silkscreen text a label must clear (EDA_TEXT::GetEffectiveTextShape). The
arithmetic follows KiCad 10.0's common/font/stroke_font.cpp, font.cpp and
eda_text.cpp step for step, its rounding included.

The glyphs are the first 95 of KiCad's newstroke font
(common/newstroke_font.cpp, Basic Latin U+0020 to U+007E), copied from
KiCad: Copyright (C) 2010 Vladimir Uryvaev, Copyright The KiCad
Developers. KiCad distributes them under the GNU General Public License,
version 2 or (at your option) any later version; kforge uses them under
version 3 or later, as it is itself licensed. Each glyph is a string of
two-letter points offset from 'R': the first pair is the glyph's left and
right edge, " R" lifts the pen. A character outside them is refused by
the caller.
"""

from __future__ import annotations

import itertools
import math

GLYPHS = (
    "JZ",  # ' '
    "MWRYSZR[QZRYR[ RRSQGRFSGRSRF",  # '!'
    "JZNFNJ RVFVJ",  # '"'
    "H]LM[M RRDL_ RYVJV RS_YD",  # '#'
    "H\\LZO[T[VZWYXWXUWSVRTQPPNOMNLLLJMHNGPFUFXG RRCR^",  # '$'
    "F^J[ZF RMFOGPIOKMLKKJIKGMF RYZZXYVWUUVTXUZW[YZ",  # '%'
    "E_[[Z[XZUWPQNNMKMINGPFQFSGTITJSLRMLQKRJTJWKYLZN[Q[SZTYWUXRXP",  # '&'
    "MWSFQJ",  # "'"
    "KYVcUbS_R]QZPUPQQLRISGUDVC",  # '('
    "KYNcObQ_R]SZTUTQSLRIQGODNC",  # ')'
    "JZRFRK RMIRKWI ROORKUO",  # '*'
    "E_JSZS RR[RK",  # '+'
    "MWSZS[R]Q^",  # ','
    "E_JSZS",  # '-'
    "MWRYSZR[QZRYR[",  # '.'
    "G][EI`",  # '/'
    "H\\QFSFUGVHWJXNXSWWVYUZS[Q[OZNYMWLSLNMJNHOGQF",  # '0'
    "H\\X[L[ RR[RFPINKLL",  # '1'
    "H\\LHMGOFTFVGWHXJXLWOK[X[",  # '2'
    "H\\KFXFQNTNVOWPXRXWWYVZT[N[LZKY",  # '3'
    "H\\VMV[ RQELTYT",  # '4'
    "H\\WFMFLPMOONTNVOWPXRXWWYVZT[O[MZLY",  # '5'
    "H\\VFRFPGOHMKLOLWMYNZP[T[VZWYXWXRWPVOTNPNNOMPLR",  # '6'
    "H\\KFYFP[",  # '7'
    "H\\PONNMMLKLJMHNGPFTFVGWHXJXKWMVNTOPONPMQLSLWMYNZP[T[VZWYXWXSWQVPTO",  # '8'
    "H\\N[R[TZUYWVXRXJWHVGTFPFNGMHLJLOMQNRPSTSVRWQXO",  # '9'
    "MWRYSZR[QZRYR[ RRNSORPQORNRP",  # ':'
    "MWSZS[R]Q^ RRNSORPQORNRP",  # ';'
    "E_ZMJSZY",  # '<'
    "E_JPZP RZVJV",  # '='
    "E_JMZSJY",  # '>'
    "I[QYRZQ[PZQYQ[ RMGOFTFVGWIWKVMUNSORPQRQS",  # '?'
    "D_VQUPSOQOOPNQMSMUNWOXQYSYUXVW RVOVWWXXXZW[U[PYMVKRJNKKMIPHTIXK[N]R^V]Y[",  # '@'
    "I[MUWU RK[RFY[",  # 'A'
    "G\\SPVQWRXTXWWYVZT[L[LFSFUGVHWJWLVNUOSPLP",  # 'B'
    "F[WYVZS[Q[NZLXKVJRJOKKLINGQFSFVGWH",  # 'C'
    "G\\L[LFQFTGVIWKXOXRWVVXTZQ[L[",  # 'D'
    "H[MPTP RW[M[MFWF",  # 'E'
    "HZTPMP RM[MFWF",  # 'F'
    "F[VGTFQFNGLIKKJOJRKVLXNZQ[S[VZWYWRSR",  # 'G'
    "G]L[LF RLPXP RX[XF",  # 'H'
    "MWR[RF",  # 'I'
    "JZUFUUTXRZO[M[",  # 'J'
    "G\\L[LF RX[OO RXFLR",  # 'K'
    "HYW[M[MF",  # 'L'
    "F^K[KFRUYFY[",  # 'M'
    "G]L[LFX[XF",  # 'N'
    "G]PFTFVGXIYMYTXXVZT[P[NZLXKTKMLINGPF",  # 'O'
    "G\\L[LFTFVGWHXJXMWOVPTQLQ",  # 'P'
    "G]Z]X\\VZSWQVOV RP[NZLXKTKMLINGPFTFVGXIYMYTXXVZT[P[",  # 'Q'
    "G\\X[QQ RL[LFTFVGWHXJXMWOVPTQLQ",  # 'R'
    "H\\LZO[T[VZWYXWXUWSVRTQPPNOMNLLLJMHNGPFUFXG",  # 'S'
    "JZLFXF RR[RF",  # 'T'
    "G]LFLWMYNZP[T[VZWYXWXF",  # 'U'
    "I[KFR[YF",  # 'V'
    "F^IFN[RLV[[F",  # 'W'
    "H\\KFY[ RYFK[",  # 'X'
    "I[RQR[ RKFRQYF",  # 'Y'
    "H\\KFYFK[Y[",  # 'Z'
    "KYVbQbQDVD",  # '['
    "KYID[_",  # '\\'
    "KYNbSbSDND",  # ']'
    "LXNHREVH",  # '^'
    "JZJ]Z]",  # '_'
    "NVPESH",  # '`'
    "I\\W[WPVNTMPMNN RWZU[P[NZMXMVNTPSUSWR",  # 'a'
    "H[M[MF RMNOMSMUNVOWQWWVYUZS[O[MZ",  # 'b'
    "HZVZT[P[NZMYLWLQMONNPMTMVN",  # 'c'
    "I\\W[WF RWZU[Q[OZNYMWMQNOONQMUMWN",  # 'd'
    "I[VZT[P[NZMXMPNNPMTMVNWPWRMT",  # 'e'
    "MYOMWM RR[RISGUFWF",  # 'f'
    "I\\WMW^V`UaSbPbNa RWZU[Q[OZNYMWMQNOONQMUMWN",  # 'g'
    "H[M[MF RV[VPUNSMPMNNMO",  # 'h'
    "MWR[RM RRFQGRHSGRFRH",  # 'i'
    "MWRMR_QaObNb RRFQGRHSGRFRH",  # 'j'
    "IZN[NF RPSV[ RVMNU",  # 'k'
    "MXU[SZRXRF",  # 'l'
    "D`I[IM RIOJNLMOMQNRPR[ RRPSNUMXMZN[P[[",  # 'm'
    "I\\NMN[ RNOONQMTMVNWPW[",  # 'n'
    "H[P[NZMYLWLQMONNPMSMUNVOWQWWVYUZS[P[",  # 'o'
    "H[MMMb RMNOMSMUNVOWQWWVYUZS[O[MZ",  # 'p'
    "I\\WMWb RWZU[Q[OZNYMWMQNOONQMUMWN",  # 'q'
    "KXP[PM RPQQORNTMVM",  # 'r'
    "J[NZP[T[VZWXWWVUTTQTOSNQNPONQMTMVN",  # 's'
    "MYOMWM RRFRXSZU[W[",  # 't'
    "H[VMV[ RMMMXNZP[S[UZVY",  # 'u'
    "JZMMR[WM",  # 'v'
    "G]JMN[RQV[ZM",  # 'w'
    "IZL[WM RLMW[",  # 'x'
    "JZMMR[ RWMR[P`OaMb",  # 'y'
    "IZLMWML[W[",  # 'z'
    "KYVcUcSbR`RVQTOSQRRPRFSDUCVC",  # '{'
    "H\\RbRD",  # '|'
    "KYNcOcQbR`RVSTUSSRRPRFQDOCNC",  # '}'
    "KZMSNRPQTSVRWQ",  # '~'
)

SCALE = 1.0 / 21.0  # STROKE_FONT_SCALE: font units to the glyph's size
FONT_OFFSET = -8  # moves the origin to the baseline
INTER_CHAR = 0.2
ITALIC_TILT = 1.0 / 8


def kiround(v: float) -> int:
    """Round half away from zero, as KiCad's KiROUND does."""
    return int(math.copysign(math.floor(abs(v) + 0.5), v))


def supported(text: str) -> bool:
    """Whether every character of the text is one of the glyphs here, and
    none is markup or a line break KiCad would treat apart."""
    return all(" " <= c <= "~" for c in text) and "{" not in text


def _parse(code: str) -> tuple[float, list[list[tuple[float, float]]]]:
    start = (ord(code[0]) - ord("R")) * SCALE
    end = (ord(code[1]) - ord("R")) * SCALE
    strokes: list[list[tuple[float, float]]] = []
    down = False
    for i in range(2, len(code), 2):
        a, b = code[i], code[i + 1]
        if a == " " and b == "R":
            down = False
            continue
        x = (ord(a) - ord("R")) * SCALE - start
        y = (ord(b) - ord("R") + FONT_OFFSET) * SCALE
        if not down:
            strokes.append([])
            down = True
        strokes[-1].append((x, y))
    return end - start, strokes


_FONT = [_parse(code) for code in GLYPHS]


def _glyph(c: str):
    return _FONT[ord(c) - ord(" ")]


def advance(text: str, size_x: int) -> int:
    """How far the pen moves over the text (STROKE_FONT::GetTextAsGlyphs)."""
    cursor = 0
    for c in text:
        width = _glyph(c)[0]
        cursor += kiround(size_x * width)
    return cursor


def extents(text: str, size_x: int, size_y: int, thickness: int) -> tuple[int, int]:
    """The text's width and height (FONT::StringBoundaryLimits): the run of
    glyphs less the space after the last, by the glyph height, both grown
    by one and a half strokes."""
    w = advance(text, size_x) - kiround(size_x * INTER_CHAR)
    grow = kiround(thickness * 1.5)
    return abs(w) + 2 * grow, size_y + 2 * grow


def text_box(
    text: str,
    pos: tuple[int, int],
    size: tuple[int, int],
    thickness: int,
    h_align: str,
    v_align: str,
    italic: bool = False,
) -> tuple[int, int, int, int]:
    """The text's box, unrotated, as (left, top, right, bottom)
    (EDA_TEXT::GetTextBox for one line of stroke text)."""
    w, h = extents(text, size[0], size[1], thickness)
    fudge = kiround(h * 0.17)
    h += fudge
    x, y = pos
    italic_offset = kiround(size[1] * ITALIC_TILT) if italic else 0
    if h_align == "center":
        x -= _cdiv(w - italic_offset, 2)
    elif h_align == "right":
        x -= w - italic_offset
    if v_align == "top":
        y -= fudge
    elif v_align == "center":
        y -= _cdiv(h, 2)
    else:
        y = y - h + fudge
    return x, y, x + w, y + h


def strokes(
    text: str,
    pos: tuple[int, int],
    size: tuple[int, int],
    stroke: int,
    angle: float,
    mirrored: bool,
    h_align: str,
    v_align: str,
    italic: bool = False,
) -> list[tuple[int, int, int, int]]:
    """Each straight stroke of one line of text, its ends in nanometres
    (FONT::Draw through CALLBACK_GAL, as GetEffectiveTextShape collects
    them). `stroke` is the text's own stroke width, which places it;
    `angle` is the angle it is drawn at."""
    sx, sy = size
    height = int(sy * 1.17)
    off_x = int(stroke / 1.52)
    off_y = int(sy - stroke * 0.052)
    if v_align == "center":
        off_y -= _cdiv(height, 2)
    elif v_align == "bottom":
        off_y -= height
    run = advance(text, sx)
    if h_align == "center":
        off_x = -_cdiv(run, 2)
    elif h_align == "right":
        off_x = -(run + off_x)
    ox, oy = pos
    cursor = ox + off_x
    base = oy + off_y
    tilt = ITALIC_TILT if italic else 0.0
    out = []
    for c in text:
        width, lines = _glyph(c)
        for line in lines:
            pts = []
            for gx, gy in line:
                x, y = gx * sx, gy * sy
                if tilt:
                    x -= y * tilt
                x += cursor
                y += base
                if mirrored:
                    x = ox - (x - ox)
                x, y = _turn(x, y, ox, oy, angle)
                pts.append((_trunc(x), _trunc(y)))
            out += [(*a, *b) for a, b in itertools.pairwise(pts)]
        cursor += kiround(sx * width)
    return out


def _turn(x: float, y: float, ox: float, oy: float, angle: float):
    """RotatePoint for doubles: exact at quarter turns."""
    a = angle % 360.0
    if a == 0:
        return x, y
    dx, dy = x - ox, y - oy
    if a == 90:
        dx, dy = dy, -dx
    elif a == 180:
        dx, dy = -dx, -dy
    elif a == 270:
        dx, dy = -dy, dx
    else:
        s, c = math.sin(math.radians(a)), math.cos(math.radians(a))
        dx, dy = dy * s + dx * c, dy * c - dx * s
    return dx + ox, dy + oy


def _trunc(v: float) -> int:
    """A double to an int as C++ casts it: toward zero."""
    return int(v)


def _cdiv(a: int, b: int) -> int:
    """Integer division as C++ does it: toward zero."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q
