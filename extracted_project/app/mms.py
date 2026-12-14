"""Typed IEC 61850 monitoring through libIEC61850. The only client operations are reads."""
import ctypes as C
import math
import os
import time
from pathlib import Path

P=C.c_void_p; S=C.c_char_p; I=C.c_int; U=C.c_uint32; H=C.c_uint16; B=C.c_bool; F=C.c_float
INVALID_OLD=0x82
TEST=0x800
BENCH={
    -1:("Ind1","SPS",True), -2:("Dps1","DPS",1),
    -3:("AnIn1","MV",66.25), -4:("IntIn1","INS",9),
}
STANDARD_LEAF={"SPS":"stVal","DPS":"stVal","INS":"stVal","MV":"mag.f"}

def encode_timestamp(ms,flags=0x3f):
    sec,part=divmod(ms,1000)
    return sec.to_bytes(4,"big")+((part*(1<<24)+500)//1000).to_bytes(3,"big")+bytes([flags])

def quality_name(q):
    names=[("GOOD","RESERVED","INVALID","QUESTIONABLE")[q&3]]
    names += [s for bit,s in ((4,"OVERFLOW"),(8,"OUT OF RANGE"),(16,"BAD REFERENCE"),(32,"OSCILLATORY"),
             (64,"FAILURE"),(128,"OLD DATA"),(256,"INCONSISTENT"),(512,"INACCURATE"),
             (1024,"SUBSTITUTED"),(2048,"TEST"),(4096,"BLOCKED")) if q & bit]
    return " · ".join(names)

class Stack:
    def __init__(self,path=None):
        path=path or (Path(__file__).resolve().parents[1]/"runtime"/"iec61850.dll" if os.name=="nt" else "libiec61850.so")
        self.lib=C.CDLL(str(path))
        def fn(name,res,*args):
            f=getattr(self.lib,name);f.restype=res;f.argtypes=list(args);setattr(self,name,f)
        fn("IedModel_create",P,S);fn("IedModel_destroy",None,P)
        for n in ("LogicalDevice_create","LogicalNode_create"):fn(n,P,S,P)
        fn("ModelNode_getChild",P,P,S)
        for n in ("SPS","DPS","INS","ENS"):fn("CDC_"+n+"_create",P,S,P,U)
        fn("CDC_MV_create",P,S,P,U,B)
        fn("IedServerConfig_create",P);fn("IedServerConfig_destroy",None,P)
        for n in ("FileService","DynamicDataSetService","LogService","EditSG"):fn("IedServerConfig_enable"+n,None,P,B)
        fn("IedServerConfig_setMaxMmsConnections",None,P,I);fn("IedServer_createWithConfig",P,P,P,P)
        fn("IedServer_setLocalIpAddress",None,P,S);fn("IedServer_setWriteAccessPolicy",None,P,I,I)
        for n in ("stop","destroy","lockDataModel","unlockDataModel"):fn("IedServer_"+n,None,P)
        fn("IedServer_start",None,P,I);fn("IedServer_isRunning",B,P)
        for n,t in (("FloatAttributeValue",F),("BooleanAttributeValue",B),("Int32AttributeValue",C.c_int32),("DbposValue",I),("Quality",H),("TimestampAttributeValue",P)):
            fn("IedServer_update"+n,None,P,P,t)
        fn("IedConnection_create",P);fn("IedConnection_destroy",None,P);fn("IedConnection_close",None,P)
        fn("IedConnection_setConnectTimeout",None,P,U);fn("IedConnection_setRequestTimeout",None,P,U)
        fn("IedConnection_connect",None,P,C.POINTER(I),S,I)
        for n in ("readObject","getVariableSpecification"):fn("IedConnection_"+n,P,P,C.POINTER(I),S,I)
        fn("MmsVariableSpecification_destroy",None,P);fn("MmsVariableSpecification_getChildValue",P,P,P,S)
        fn("MmsValue_delete",None,P);fn("MmsValue_getType",I,P);fn("MmsValue_getBoolean",B,P)
        fn("MmsValue_getBitStringSize",I,P);fn("Quality_fromMmsValue",H,P);fn("Dbpos_fromMmsValue",I,P)
        fn("MmsValue_toInt32",C.c_int32,P);fn("MmsValue_toDouble",C.c_double,P)
        fn("MmsValue_getUtcTimeInMs",C.c_uint64,P);fn("MmsValue_getUtcTimeBuffer",P,P)

class Mirror:
    def __init__(self,stack,points,port=18102):
        self.s=stack;self.model=stack.IedModel_create(b"KGSMON");self.server=None;self.started=False;self.handles={}
        if not self.model: raise RuntimeError("Cannot allocate the IEC 61850 model")
        try:
            lds={};lns={}
            for name in ("Bench","Station"):
                ld=stack.LogicalDevice_create(name.encode(),self.model);lds[name]=ld
                lln=stack.LogicalNode_create(b"LLN0",ld);stack.CDC_ENS_create(b"Beh",lln,0)
                lphd=stack.LogicalNode_create(b"LPHD1",ld);stack.CDC_INS_create(b"PhyHealth",lphd,0)
            def add(n,ld,ln,name,kind):
                key=(ld,ln)
                if key not in lns:lns[key]=stack.LogicalNode_create(ln.encode(),lds[ld])
                parent=lns[key]; fn=getattr(stack,"CDC_"+kind+"_create")
                obj=fn(name.encode(),parent,0,False) if kind=="MV" else fn(name.encode(),parent,0)
                if not obj:raise RuntimeError("Cannot allocate mirror point "+name)
                def child(path):
                    node=obj
                    for part in path.split("."):
                        node=stack.ModelNode_getChild(node,part.encode())
                        if not node:raise RuntimeError("Missing attribute "+name+"."+path)
                    return node
                self.handles[n]=(kind,child(STANDARD_LEAF[kind]),child("q"),child("t"))
            for n,(name,kind,_) in BENCH.items():add(n,"Bench","GGIO1",name,kind)
            for p in points:
                if p["read"]:
                    ln,do=p["mirror"].split("/")[1].split(".");add(p["n"],"Station",ln,do,p["read"]["kind"])
            cfg=stack.IedServerConfig_create()
            try:
                for feature in ("FileService","DynamicDataSetService","LogService","EditSG"):getattr(stack,"IedServerConfig_enable"+feature)(cfg,False)
                stack.IedServerConfig_setMaxMmsConnections(cfg,6);self.server=stack.IedServer_createWithConfig(self.model,None,cfg)
            finally:stack.IedServerConfig_destroy(cfg)
            if not self.server:raise RuntimeError("IEC 61850 server creation failed")
            stack.IedServer_setLocalIpAddress(self.server,b"127.0.0.1")
            for fc in (2,3,4,5,7):stack.IedServer_setWriteAccessPolicy(self.server,fc,1)
            empty=C.create_string_buffer(bytes(7)+b"\x3f",8)
            for _,_,q,t in self.handles.values():
                stack.IedServer_updateQuality(self.server,q,INVALID_OLD);stack.IedServer_updateTimestampAttributeValue(self.server,t,empty)
            for n,(_,_,val) in BENCH.items():self.update(n,val,TEST,encode_timestamp(time.time_ns()//1_000_000))
            stack.IedServer_start(self.server,port);self.started=stack.IedServer_isRunning(self.server)
            if not self.started:raise RuntimeError(f"Cannot listen on 127.0.0.1:{port}")
        except BaseException:
            self.close();raise

    def update(self,n,value,quality,utc=None):
        k,v,q,t=self.handles[n];s=self.s
        s.IedServer_lockDataModel(self.server)
        try:
            if value is not None:
                fn={"SPS":s.IedServer_updateBooleanAttributeValue,"DPS":s.IedServer_updateDbposValue,"INS":s.IedServer_updateInt32AttributeValue,"MV":s.IedServer_updateFloatAttributeValue}[k]
                fn(self.server,v,value)
            if utc is not None:s.IedServer_updateTimestampAttributeValue(self.server,t,C.create_string_buffer(utc,8))
            s.IedServer_updateQuality(self.server,q,quality)
        finally:s.IedServer_unlockDataModel(self.server)
    def close(self):
        if self.server:
            if self.started:self.s.IedServer_stop(self.server)
            self.s.IedServer_destroy(self.server);self.server=None
        if self.model:self.s.IedModel_destroy(self.model);self.model=None

class ReadError(OSError):
    def __init__(self,operation,code):
        self.code=code
        super().__init__(f"{operation} (IEC client error {code})")

class Reader:
    def __init__(self,stack,host,port):
        self.s=stack;self.conn=stack.IedConnection_create();self.specs={}
        if not self.conn:raise RuntimeError("Cannot allocate MMS client")
        stack.IedConnection_setConnectTimeout(self.conn,1800);stack.IedConnection_setRequestTimeout(self.conn,1800)
        err=I()
        stack.IedConnection_connect(self.conn,C.byref(err),host.encode("ascii"),port)
        if err.value:
            self.close();raise OSError(f"MMS association failed (IEC client error {err.value})")
    def read(self,b):
        s=self.s;key=(b["ref"],b["fc"]);fc={"ST":0,"MX":1}[b["fc"]];ref=b["ref"].encode();err=I()
        if key not in self.specs:
            spec=s.IedConnection_getVariableSpecification(self.conn,C.byref(err),ref,fc)
            if err.value or not spec:
                if spec:s.MmsVariableSpecification_destroy(spec)
                raise ReadError("Object specification unavailable",err.value)
            self.specs[key]=spec
        spec=self.specs[key];obj=s.IedConnection_readObject(self.conn,C.byref(err),ref,fc)
        if not obj or err.value:
            if obj:s.MmsValue_delete(obj)
            raise ReadError("Object read failed",err.value)
        try:
            def get(path,expected):
                child=s.MmsVariableSpecification_getChildValue(spec,obj,path.encode())
                if not child or s.MmsValue_getType(child)!=expected:raise ValueError("Unexpected or missing attribute "+path)
                return child
            kind=b["kind"];code={"SPS":2,"DPS":3,"INS":4,"MV":6}[kind]
            v=get(b["leaf"],code);q=get(b["q"],3);t=get(b["t"],14)
            if s.MmsValue_getBitStringSize(q)!=13:raise ValueError("Expected 13-bit IEC quality")
            if kind=="DPS" and s.MmsValue_getBitStringSize(v)!=2:raise ValueError("Expected a two-bit position")
            val={"SPS":s.MmsValue_getBoolean,"DPS":s.Dbpos_fromMmsValue,"INS":s.MmsValue_toInt32,"MV":s.MmsValue_toDouble}[kind](v)
            if kind=="MV" and (not math.isfinite(val) or abs(val)>3.4028234e38):raise ValueError("Measurement is outside the mirror float range")
            return val,int(s.Quality_fromMmsValue(q)),int(s.MmsValue_getUtcTimeInMs(t)),C.string_at(s.MmsValue_getUtcTimeBuffer(t),8)
        finally:s.MmsValue_delete(obj)
    def close(self):
        if self.conn:
            self.s.IedConnection_close(self.conn);self.s.IedConnection_destroy(self.conn);self.conn=None
        for spec in self.specs.values():self.s.MmsVariableSpecification_destroy(spec)
        self.specs.clear()
