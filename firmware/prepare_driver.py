"""Prepare a local copy of Good Display's GDEY0583T81 ESP32 example."""
import argparse
from hashlib import sha256
from pathlib import Path
import re

HASHES = {
    "Display_EPD_W21.cpp": "32d6f7c02cc5c88250fd0b430f50a2c84f4dde495e978d218506fd4065bc1008",
    "Display_EPD_W21.h": "84bd9fdd952fdea2abe4addce921c18ce9a705ae53e787bcc9a71cfb65eec793",
    "Display_EPD_W21_spi.cpp": "3864303de8b0f62e92b7798f6f720f0e06925fcc426b4562ec0068850eb77f29",
    "Display_EPD_W21_spi.h": "0f2e1035792c29e0c78dc988f183435ef1e02f26ab57178bcd48ddceba4b01b6",
}
BUSY_BODY = """{
    const unsigned long started = millis();
    while (isEPD_W21_BUSY == 0) {
        if (millis() - started >= 15000) {
            Serial.println("[ERROR] BUSY stayed low for 15s. Attempting power-off; halted until reset.");
            EPD_W21_WriteCMD(0x02);
            delay(100);
            EPD_W21_WriteCMD(0x07);
            EPD_W21_WriteDATA(0xA5);
            while (true) delay(1000);
        }
        delay(1);
    }
    Serial.printf("[EPD] BUSY released after %lu ms\\n", millis() - started);
}"""
OLD_FRAME = """EPD_W21_WriteCMD(0x10);
    for (i = 0; i < EPD_ARRAY; ++i)
        EPD_W21_WriteDATA(previous[i]);
    """


def prepare(source):
    files = {}
    for filename, digest in HASHES.items():
        data = (source / filename).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected {filename}. Use A32-GDEY0583T81-FP4G-V2.0.")
        files[filename] = data

    # The checksums above pin the functions and their exact input layout.
    signature = "EPD_Dis_PartAll(const unsigned char * datas)"
    expanded = "EPD_Dis_PartAll(const unsigned char *datas, const unsigned char *previous)"
    for filename in ("Display_EPD_W21.h", "Display_EPD_W21.cpp"):
        code = files[filename].decode("latin1").replace("\r\n", "\n")
        code = code.replace(signature, expanded)
        if filename.endswith(".cpp"):
            code = re.sub(r"(void lcd_chkstatus\(void\)\s*)\{.*?^\}", lambda m: m[1] + BUSY_BODY,
                          code, count=1, flags=re.S | re.M)
            start = code.index(expanded)
            end = code.index("\n}", start)
            partial = code[start:end].replace("x_end%256-1", "x_end%256").replace("y_end%256-1", "y_end%256")
            partial = partial.replace("EPD_W21_WriteCMD(0x13);", OLD_FRAME + "EPD_W21_WriteCMD(0x13);")
            code = code[:start] + partial + code[end:]
        files[filename] = code.encode("latin1")

    target = Path(__file__).resolve().parent / "src" / "vendor"
    target.mkdir(parents=True, exist_ok=True)
    for filename, data in files.items():
        path = target / filename
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    print(f"Prepared {len(files)} driver files in {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Extracted GDEY0583T81_Arduino directory")
    try:
        prepare(parser.parse_args().source)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
