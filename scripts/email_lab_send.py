"""Send the email gateway laboratory test cases to the local lab Postfix.

    python scripts/email_lab_send.py            # all cases to 127.0.0.1:2525
    python scripts/email_lab_send.py clean eicar

Only the lab domain (lab.allsafe.test) is accepted by the lab gateway; delivered mail
appears in Mailpit (http://127.0.0.1:8025). Nothing here is real malware: EICAR and GTUBE
are the industry-standard harmless test strings for antivirus and spam engines.
"""

import argparse
import io
import smtplib
import zipfile
from email.message import EmailMessage

SENDER = "tester@sender.example"
RECIPIENT = "alice@lab.allsafe.test"
# Assembled at run time so that the script file itself is not flagged by local antivirus.
EICAR = "".join(
    [  # noqa: FLY002 - kept split on purpose (see above)
        "X5O!P%@AP[4\\PZX54(P^)7CC)7}$",
        "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*",
    ]
)
GTUBE = "XJS*C4JDBQADN1.NSBN3*2IDNEN*GTUBE-STANDARD-ANTI-UBE-TEST-EMAIL*C.34X"


def base(subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = f"Lab Tester <{SENDER}>"
    message["To"] = RECIPIENT
    message["Subject"] = f"[ALLSAFE lab] {subject}"
    message.set_content(body)
    return message


def encrypted_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("invoice.pdf", b"%PDF-1.4 lab")
    data = bytearray(buffer.getvalue())
    # Set the "encrypted" flag; the gateway must treat the archive as not inspectable.
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = 0
        while (index := data.find(signature, start)) != -1:
            data[index + offset] |= 0x1
            start = index + 4
    return bytes(data)


def cases() -> dict[str, EmailMessage]:
    clean = base("Clean message", "Meeting moved to 14:00. No links, no attachments.")
    eicar = base(
        "Antivirus test (EICAR)", "Attachment is the EICAR antivirus test file."
    )
    eicar.add_attachment(
        EICAR.encode(),
        maintype="application",
        subtype="octet-stream",
        filename="eicar.com.txt",
    )
    spam = base(
        "Spam test (GTUBE)", f"This message carries the GTUBE test string:\n{GTUBE}\n"
    )
    link = base("Link check", "Please verify your account: https://example.com/login")
    zipped = base("Password-protected archive", "The password is 1234.")
    zipped.add_attachment(
        encrypted_zip(), maintype="application", subtype="zip", filename="invoice.zip"
    )
    exe = base("Executable attachment", "Run the attached update.")
    exe.add_attachment(
        b"MZ\x90\x00 lab placeholder, not a program",
        maintype="application",
        subtype="octet-stream",
        filename="update.exe",
    )
    return {
        "clean": clean,
        "eicar": eicar,
        "gtube": spam,
        "link": link,
        "zip": zipped,
        "exe": exe,
    }


def main() -> int:
    available = cases()
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "names", nargs="*", help=f"cases to send: {', '.join(available)}"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2525)
    args = parser.parse_args()
    names = args.names or list(available)
    unknown = sorted(set(names) - set(available))
    if unknown:
        parser.error(f"unknown case(s): {', '.join(unknown)}")
    with smtplib.SMTP(args.host, args.port, timeout=30) as client:
        for name in names:
            client.send_message(available[name], from_addr=SENDER, to_addrs=[RECIPIENT])
            print(f"sent {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
