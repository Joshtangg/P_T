"""Makes one QR code per place. Scanning it opens CampusNav with 'I'm here' set.
Run:  python make_qr.py
Needs:  pip install "qrcode[pil]"
"""
import os
import socket
import qrcode

# The pilot places (building IDs from campus.geojson)
PLACES = {
    "B50": "Guard Post 1",
    "B01": "Academic Building",
    "B17": "IC Building",
    "B11": "LIRC",
    "B16": "Cafeteria",
    "B10": "Administration Building",
    "B07": "Clinic",
    "B51": "Guardhouse",
    "B52": "Guard Post 3",
}


def my_ip():
    """Find this laptop's Wi-Fi address (what a phone needs to reach the app)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


base = f"http://{my_ip()}:5000"
print("QR codes will open:", base)
print("(Your phone must be on the SAME Wi-Fi as this laptop.)")

os.makedirs("qr_codes", exist_ok=True)
for bid, name in PLACES.items():
    url = f"{base}/?from={bid}"
    img = qrcode.make(url)
    filename = f"qr_codes/{bid}_{name.replace(' ', '_')}.png"
    img.save(filename)
    print("Saved", filename, "->", url)
