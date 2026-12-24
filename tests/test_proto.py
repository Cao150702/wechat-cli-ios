from wxcli.proto import fields, string_fields


def enc_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def enc_len(field, data):
    return enc_varint((field << 3) | 2) + enc_varint(len(data)) + data


def enc_int(field, value):
    return enc_varint((field << 3) | 0) + enc_varint(value)


def test_fields_roundtrip():
    blob = enc_len(1, "昵称".encode()) + enc_len(2, b"alias") + enc_int(4, 42)
    got = list(fields(blob))
    assert got[0][0] == 1 and got[0][2].decode() == "昵称"
    assert got[1][2] == b"alias"
    assert got[2] == (4, 0, 42)


def test_string_fields_keeps_first_value():
    blob = enc_len(1, b"first") + enc_len(1, b"second") + enc_int(2, 9)
    assert string_fields(blob) == {1: "first"}
