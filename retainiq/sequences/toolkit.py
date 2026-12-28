"""What a clinic hands out to ask for reviews: a QR code for its review link and one neutral invitation.

The wording is fixed on purpose: everyone gets the same request for honest feedback, with no reward and no steering by how happy
they seem (review gating and incentives break Google's policy).
"""
import base64
import io

import segno

INVITATION = "Hello, thank you for visiting {clinic}. We would welcome your honest feedback. You can leave a review here: {url}"


def build(clinic_name: str, url: str | None) -> dict:
    if not url:
        return {"clinic_name": clinic_name, "review_url": None, "invitation": None, "qr_svg": None, "qr_png": None}
    qr = segno.make_qr(url, error="m")      # make_qr: never a Micro QR, which many phone cameras cannot read

    def data_uri(kind: str, mime: str) -> str:
        out = io.BytesIO()
        qr.save(out, kind=kind, scale=10, border=4)
        return f"data:{mime};base64,{base64.b64encode(out.getvalue()).decode()}"

    return {"clinic_name": clinic_name, "review_url": url, "invitation": INVITATION.format(clinic=clinic_name, url=url),
            "qr_svg": data_uri("svg", "image/svg+xml"), "qr_png": data_uri("png", "image/png")}
