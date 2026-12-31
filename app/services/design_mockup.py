"""HTML原本を隔離プレビューで描画できる範囲へ変換する。"""

import base64
import html
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from io import BytesIO
from uuid import UUID

from PIL import Image

from app.schemas.design_content import HtmlMockup

ELEMENTS = frozenset(
    """
    address article aside b blockquote br button caption code col colgroup dd details
    div dl dt em fieldset figcaption figure footer h1 h2 h3 h4 h5 h6 header hr i img
    input
    label legend li main mark nav ol optgroup option p pre s section select small span
    strong sub summary sup table tbody td textarea tfoot th thead tr u ul
""".split()
)
VOID = {"br", "col", "hr", "img", "input"}
ATTRIBUTES = frozenset(
    """
    alt aria-hidden aria-label class colspan disabled for height id max maxlength min
    minlength multiple name open placeholder readonly required role rowspan scope
    selected size step title type value width
""".split()
)
# 外部・文書内の参照を持てる要素（use・image・foreignObjectなど）は含めない。
SVG_ELEMENTS = frozenset(
    "svg g path circle ellipse line polyline polygon rect text tspan".split()
)
SVG_ATTRIBUTES = frozenset(
    """
    clip-rule cx cy d dominant-baseline dx dy fill fill-opacity fill-rule font-family
    font-size font-weight height opacity points preserveaspectratio r rx ry stroke
    stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin
    stroke-miterlimit stroke-opacity stroke-width text-anchor transform vector-effect
    viewbox width x x1 x2 y y1 y2
""".split()
)
MAX_SVG_DEPTH = 64
SVG_ATTRIBUTE_NAMES = {
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
}
RASTER_URL = re.compile(r"data:image/(png|jpeg|webp);base64,([a-zA-Z0-9+/=]+)\Z")
BODY_IMAGE_PREFIX = "/api/body-images/"
CSS_RESOURCE = re.compile(r"[@<>\\]|url\s*\(|image-set\s*\(|/\*", re.IGNORECASE)
# 画面幅などの条件だけを許し、@importや@font-faceはCSS_RESOURCEで止める。
MEDIA_QUERY = re.compile(r"@media\b((?:[^{}@;<>\\]|[<>](?=[=\s\d]))*)\{", re.IGNORECASE)
CSP = (
    "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "connect-src 'none'; font-src 'none'; frame-src 'none'; object-src 'none'; "
    "form-action 'none'; base-uri 'none'"
)


def css_allowed(css: str) -> bool:
    """外部の読み込みにつながる記述がないCSSだけを通す。"""
    unwrapped = MEDIA_QUERY.sub(lambda match: re.sub("[<>]", " ", match[1]) + "{", css)
    return CSS_RESOURCE.search(unwrapped) is None


def safe_raster_url(value: str) -> bool:
    """小さな実画像のみを許可する。SVG・外部・内部オブジェクトURLは通さない。"""
    match = RASTER_URL.fullmatch(value)
    if match is None or len(match[2]) > 135000:
        return False
    try:
        with Image.open(BytesIO(base64.b64decode(match[2], validate=True))) as image:
            if (
                image.width * image.height > 4_000_000
                or image.format != match[1].upper()
            ):
                return False
            image.verify()
    except Exception:
        # Pillowは壊れた画像でIndexErrorなども出す。1件で一覧全体を失敗させない。
        return False
    return True


class MockupParser(HTMLParser):
    """許可する要素と属性からプレビュー本文を再構成する。"""

    def __init__(
        self,
        images: Mapping[UUID, str] | None = None,
        *,
        collect_only: bool = False,
    ):
        super().__init__(convert_charrefs=True)
        self.output: list[str] = []
        self.skip: str | None = None
        self.svg: list[str] = []
        self.references: list[UUID] = []
        self.images = images or {}
        self.collect_only = collect_only

    def handle_starttag(self, tag, attrs):
        if self.skip is not None:
            return
        if tag in {"script", "style", "iframe", "object", "template", "math"}:
            self.skip = tag
            return
        if self.svg or tag == "svg":
            self._start_svg(tag, attrs)
            return
        if tag not in ELEMENTS:
            return
        clean = []
        for key, value in attrs:
            value = value or ""
            if tag == "img" and key == "src":
                relative = value.removeprefix(BODY_IMAGE_PREFIX)
                if relative != value and len(relative) == 36:
                    try:
                        identifier = UUID(relative)
                    except ValueError:
                        continue
                    self.references.append(identifier)
                    if not self.collect_only and identifier in self.images:
                        value = self.images[identifier]
                if not self.collect_only and safe_raster_url(value):
                    clean.append(f' src="{html.escape(value, quote=True)}"')
            elif (
                key in ATTRIBUTES or (key == "style" and css_allowed(value))
            ) and not self.collect_only:
                clean.append(f' {key}="{html.escape(value, quote=True)}"')
        if not self.collect_only:
            self.output.append(f"<{tag}{''.join(clean)}>")

    def _start_svg(self, tag, attrs):
        """図形と文字だけを残す。SVGの中のHTMLは要素も文字も出力しない。"""
        if len(self.svg) >= MAX_SVG_DEPTH:
            return
        self.svg.append(tag)
        if tag not in SVG_ELEMENTS or self.collect_only:
            return
        clean = []
        for key, value in attrs:
            value = value or ""
            if key in {"class", "id", "role", "aria-hidden", "aria-label"} or (
                (key in SVG_ATTRIBUTES or key == "style") and css_allowed(value)
            ):
                name = SVG_ATTRIBUTE_NAMES.get(key, key)
                clean.append(f' {name}="{html.escape(value, quote=True)}"')
        self.output.append(f"<{tag}{''.join(clean)}>")

    def _end_svg(self, tag):
        """閉じ忘れた子要素も含めて閉じ、対応する開始のない終了は無視する。"""
        while tag in self.svg:
            opened = self.svg.pop()
            if opened in SVG_ELEMENTS and not self.collect_only:
                self.output.append(f"</{opened}>")
            if opened == tag:
                return

    def close(self):
        """閉じ忘れたSVGで、後に続く文書の構造を崩さない。"""
        super().close()
        if self.svg:
            self._end_svg(self.svg[0])

    def handle_endtag(self, tag):
        if self.skip is not None:
            if tag == self.skip:
                self.skip = None
            return
        if self.svg:
            self._end_svg(tag)
            return
        if not self.collect_only and tag in ELEMENTS and tag not in VOID:
            self.output.append(f"</{tag}>")

    def handle_data(self, data):
        if self.svg and self.svg[-1] not in {"text", "tspan"}:
            return
        if self.skip is None and not self.collect_only:
            self.output.append(html.escape(data, quote=False))


def mockup_image_references(markup: str) -> list[UUID]:
    """描画対象のimgだけから、出現順に案件内ファイル参照を抽出する。"""
    if BODY_IMAGE_PREFIX not in markup:
        return []
    parser = MockupParser(collect_only=True)
    parser.feed(markup)
    parser.close()
    return parser.references


def mockup_document(
    mockup: HtmlMockup, images: Mapping[UUID, str] | None = None
) -> tuple[str, bool]:
    """スクリプト・ナビゲーション・通信を許可しない文書を生成する。"""
    parser = MockupParser(images)
    parser.feed(mockup.html)
    parser.close()
    css_blocked = not css_allowed(mockup.css)
    style = "" if css_blocked else mockup.css
    return (
        f'<!doctype html><html><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        f'<meta name="referrer" content="no-referrer"><style>{style}</style></head>'
        f"<body>{''.join(parser.output)}</body></html>",
        css_blocked,
    )
