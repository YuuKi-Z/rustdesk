"""Read the host-side picker's production Flutter Rust Bridge methods."""
import ctypes as ct
import json
from pathlib import Path
import sys
import threading


class WireBytes(ct.Structure):
    _fields_=[("ptr",ct.c_void_p),("len",ct.c_int32)]


class DartObject(ct.Structure):
    pass


class DartArray(ct.Structure):
    _fields_=[("length",ct.c_ssize_t),("values",ct.POINTER(ct.POINTER(DartObject)))]


class DartValue(ct.Union):
    _fields_=[("string",ct.c_char_p),("int32",ct.c_int32),("int64",ct.c_int64),("array",DartArray)]


DartObject._fields_=[("type",ct.c_int),("value",DartValue)]


def decode(obj):
    val=obj.value
    # Dart's native port protocol. The generated bridge sends [status, result].
    if obj.type==0: return None
    if obj.type==2: return val.int32
    if obj.type==3: return val.int64
    if obj.type==5: return val.string.decode("utf8")
    if obj.type==6 and 0<=val.array.length<=16:
        return [decode(val.array.values[i].contents) for i in range(val.array.length)]
    raise ValueError("Unexpected Dart port type "+str(obj.type))


def run(lib):
    port_callback=ct.CFUNCTYPE(ct.c_bool,ct.c_int64,ct.POINTER(DartObject))
    received=threading.Event()
    messages=[]
    @port_callback
    def post(port,obj):
        try: messages.append(decode(obj.contents))
        except Exception as error: messages.append(str(error))
        received.set()
        return True
    lib.store_dart_post_cobject.argtypes=[port_callback]
    lib.store_dart_post_cobject.restype=None
    lib.store_dart_post_cobject(post)
    lib.new_uint_8_list_0.argtypes=[ct.c_int32]
    lib.new_uint_8_list_0.restype=ct.POINTER(WireBytes)
    lib.wire_main_get_common.argtypes=[ct.c_int64,ct.POINTER(WireBytes)]
    lib.wire_main_get_common.restype=None
    def get(key):
        received.clear()
        raw=key.encode()
        arg=lib.new_uint_8_list_0(len(raw))
        ct.memmove(arg.contents.ptr,raw,len(raw))
        lib.wire_main_get_common(71,arg)
        if not received.wait(8): raise RuntimeError("Host package's Flutter bridge did not respond")
        packet=messages[-1]
        if not isinstance(packet,list) or len(packet)!=2 or packet[0]!=0:
            raise RuntimeError("Invalid host bridge response "+repr(packet))
        return packet[1]
    if sys.platform=="win32":
        assert get("rd-qa-unknown-key")==""
        return
    candidates=json.loads(get("application-audio-candidates"))
    monitors=json.loads(get("application-audio-monitors"))
    expected={"rdgame","rdchat","rdmusic","rdlate"}
    if not expected.issubset(set(candidates)) or not monitors:
        raise RuntimeError(f"Unexpected picker response: {candidates=} {monitors=}")
    print(json.dumps({"pickerCandidates":candidates,"monitorDescriptions":monitors}),flush=True)


if __name__=="__main__":
    path=Path(sys.argv[1]).resolve()
    if sys.platform=="win32":
        import os
        with os.add_dll_directory(str(path.parent)):
            run(ct.CDLL(str(path)))
    else:
        run(ct.CDLL(str(path)))
