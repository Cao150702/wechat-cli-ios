from wxcli.decode import decode_message, iso_time, looks_compressed, preview


def row(msg, type_=1, des=0, create=1700000000, local=1, status=3):
    return (local, create, type_, des, msg, status)


def test_plain_text():
    msg = decode_message(row(b"hello"))
    assert msg["kind"] == "text"
    assert msg["text"] == "hello"
    assert msg["out"] is True


def test_group_sender():
    msg = decode_message(row(b"wxid_abc123:\nhi group"), chat_kind="group")
    assert msg["sender"] == "wxid_abc123"
    assert msg["text"] == "hi group"


def test_compressed_is_opaque():
    blob = bytes([0x28, 0xB5, 0x2F, 0xFD, 0x61, 0x05, 0x00, 0x01])
    assert looks_compressed(blob)
    msg = decode_message(row(blob))
    assert msg["text"] is None
    assert msg["compressed"] is True


def test_media_labels():
    assert decode_message(row(b"", type_=3))["label"] == "图片"
    assert decode_message(row(b"", type_=34))["label"] == "语音"
    assert decode_message(row(b"", type_=43))["label"] == "视频"


def test_app_message_xml():
    xml = b"<msg><appmsg><title>Report</title><des>desc</des><type>6</type></appmsg></msg>"
    msg = decode_message(row(xml, type_=49))
    assert msg["extra"]["title"] == "Report"
    assert "Report" in msg["text"]


def test_preview():
    msg = decode_message(row(b"a long message"))
    assert preview(msg, 6) == "a long"
    assert preview(decode_message(row(b"", type_=3))) == "[图片]"


def test_iso_time():
    assert iso_time(0) == ""
    assert len(iso_time(1700000000)) == 19
