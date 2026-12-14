"""Rebuild the offline station model from a PACiS operator export and relay inventory."""
import argparse
import csv
import gzip
import hashlib
import ipaddress
import json
import re
import textwrap
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)
GEOMETRY = {"g", "rect", "line", "path", "ellipse", "circle", "polygon", "polyline", "text"}
COORDS = {"x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "rx", "ry", "r", "height", "width", "points", "d", "transform"}
PHASE = {"General":"general", "PhsA":"phsA", "PhsB":"phsB", "PhsC":"phsC", "PhsAB":"phsAB", "PhsBC":"phsBC", "PhsCA":"phsCA"}
NUM = re.compile(r"-?\d+(?:\.\d+)?")
FEEDER = re.compile(r"\bKALA?V?W?A?D\b|\bKALVAD\b|\bKALAWAD\b|(?<=_)KALA?V?W?A?D(?=[ _-])",re.I)

def display(label):
    return FEEDER.sub("Sidheshwar",label or "")

def xml(z, member):
    info=z.getinfo(member)
    if info.file_size > 40_000_000:
        raise ValueError("Oversized engineering XML: " + member)
    data=z.read(info)
    if b"<!ENTITY" in data.replace(b"\0", b"").upper():
        raise ValueError("Entity declarations are unsupported")
    return ET.fromstring(data)

def name(e):
    return e.tag.rsplit("}",1)[-1]

def mapping(p):
    raw,cls,index=p["address"],p["class"],p["index"]
    match=re.fullmatch(r"([A-Za-z0-9_]+/[A-Za-z0-9_]+)\$(ST|MX)\$([A-Za-z0-9_]+(?:\$[A-Za-z0-9_]+)*)",raw)
    if not match:
        return
    base,fc,obj=match.groups()
    ref=base+"."+obj.replace("$",".")
    typ=leaf=None
    q="q"; ts="t"
    if fc=="ST":
        if cls=="SPS_ST": typ,leaf="SPS","stVal"
        elif cls=="DPS_ST": typ,leaf="DPS","stVal"
        elif cls in ("INS_ST","INC_ST","ENC_ST","ENS_ST"): typ,leaf="INS","stVal"
        elif cls in ("ACT_ST","ACD_ST","ACT_ST_Phs","ACD_ST_Phs") and index in PHASE:
            typ,leaf="SPS",PHASE[index]
    elif cls=="MV_MX": typ,leaf="MV","mag.f"
    elif cls=="CMV_MX": typ,leaf="MV","cVal.mag.f"
    elif cls in ("WYE_MX","DEL_MX") and index in PHASE:
        phase=PHASE[index]+"."
        typ,leaf,q,ts="MV",phase+"cVal.mag.f",phase+"q",phase+"t"
    if typ:
        return dict(ref=ref,fc=fc,kind=typ,leaf=leaf,q=q,t=ts)

def coordinates(e):
    a=e.attrib; t=name(e)
    def f(k): return float(a.get(k,"0").replace("px",""))
    if t=="line": return [(f("x1"),f("y1")),(f("x2"),f("y2"))]
    if t in ("rect","image","text"): return [(f("x"),f("y")),(f("x")+f("width"),f("y")+f("height"))]
    if t in ("ellipse","circle"):
        x,y=f("cx"),f("cy");dx=f("r") or f("rx");dy=f("r") or f("ry")
        return [(x-dx,y-dy),(x+dx,y+dy)]
    if t in ("polygon","polyline"):
        v=[float(n) for n in NUM.findall(a.get("points",""))];return list(zip(v[::2],v[1::2]))
    return []

def drawing(root,point_by_id):
    refs=set()
    def lookup(v):
        if not v: return None
        candidate=v.rsplit(".",1)[0]
        pt=point_by_id.get(candidate) or point_by_id.get(v)
        if pt: refs.add(pt["n"]);return pt
    for e in root.iter():
        for key in ("varLinkID","dataObjectProperty"):
            lookup(e.get(key))
    def tag(n,attrs): return ET.Element("{"+SVG+"}"+n,attrs)
    def clean(e):
        t=name(e)
        if t not in GEOMETRY: return
        ident=e.get("id","").split(".")[-1]
        if t=="g" and "MultiState" in ident:
            pts=[]; seen=[]
            for part in e.iter():
                pts.extend(coordinates(part))
                target=lookup(part.get("varLinkID"))
                if target and target['n'] not in seen: seen.append(target['n'])
            if pts:
                xs,ys=zip(*pts);x=(min(xs)+max(xs))/2;y=(min(ys)+max(ys))/2
                g=tag("g",{})
                if len(seen)==1: g.set("data-point",str(seen[0])); g.set("data-marker","1")
                radius=min(9,max(4,(max(xs)-min(xs))/2))
                g.append(tag("circle",{"cx":f"{x:.1f}","cy":f"{y:.1f}","r":f"{radius:.1f}","fill":"#f8faf8","stroke":"#627886","stroke-width":"1.4"}))
                label=tag("text",{"x":f"{x:.1f}","y":f"{y+radius*.55:.1f}","font-size":f"{radius*1.55:.1f}","text-anchor":"middle","fill":"#495e68"})
                label.text="?";g.append(label);return g
            return
        a={k:v for k,v in e.attrib.items() if k in COORDS and not re.search(r"[<>]|url\(",v,re.I)}
        o=tag(t,a)
        if t=="g":
            for c in e:
                node=clean(c)
                if node is not None:o.append(node)
            return o if len(o) else None
        style=dict(pair.split(":",1) for pair in e.get("style","").replace(" ","").split(";") if ":" in pair)
        if t=="text":
            raw=(e.text or "").strip()
            if not raw:return
            o.set("font-family","Segoe UI,Arial,sans-serif");o.set("font-size",style.get("font-size","12").rstrip("px"))
            o.set("font-weight",style.get("font-weight","normal"));o.set("fill","#223d48")
            v=next((c for c in e if name(c)=="odVarText"),None)
            if v is not None:
                o.text="—";pt=lookup(v.get("dataObjectProperty"))
                if pt:o.set("data-point",str(pt["n"]));o.set("data-analog","1")
            else:
                raw=display(raw)
            meta=next((c for c in e if name(c) in ("odInternalText","odVarText")),None)
            if meta is None:
                o.text=o.text or raw
                return o
            x=float(a.get("x",0));y=float(a.get("y",0))
            width=max(1,float(meta.get("textBoxWidth","100")));height=max(1,float(meta.get("textBoxHeight","20")))
            margin=max(0,float(meta.get("margin","0")));size=float(o.get("font-size","12"))
            justify=meta.get("justify","left")
            xpos=x+width/2 if justify=="center" else (x+width-margin if justify=="right" else x+margin)
            o.set("text-anchor",{"center":"middle","right":"end"}.get(justify,"start"))
            label=o.text or raw;o.text=None
            split_lines=label.replace(chr(92)+"n",chr(10)).splitlines() or [label]
            usable=max(2,width-margin*2)
            lines=[]
            for line in split_lines:
                if len(split_lines)==1 and len(line)>1 and height>=size*1.8:
                    lines.extend(textwrap.wrap(line,width=max(2,int(usable/(size*.57))),break_long_words=False,break_on_hyphens=False) or [""])
                else:lines.append(line)
            line_step=min(size*1.03,height/max(1,len(lines)))
            size=min(size,line_step*1.01)
            o.set("font-size",f"{size:.2f}");o.set("x",f"{xpos:.2f}");o.set("y",f"{y+size*.83:.2f}")
            for i,line in enumerate(lines):
                attrs={"x":f"{xpos:.2f}","y":f"{y+size*.83+i*line_step:.2f}"}
                if sum(0.32 if ch in "liI1 .-/" else .64 for ch in line)*size>usable:
                    attrs.update(textLength=f"{usable:.1f}",lengthAdjust="spacingAndGlyphs")
                part=tag("tspan",attrs);part.text=line;o.append(part)
            return o
        if t=="rect" and not e.get("id") and e.get("x")=="0" and e.get("y")=="0":
            o.set("fill","#f5f8f6");return o
        fill=style.get("fill","none");stroke=style.get("stroke","none")
        if fill not in ("none","transparent") and style.get("fill-opacity")!="0":
            o.set("fill","#dfe8e7" if fill!="rgb(0,0,0)" else "#c9d8d6")
        else:o.set("fill","none")
        if stroke!="none":
            o.set("stroke",{"rgb(255,0,0)":"#9a593f","rgb(250,0,0)":"#9a593f","rgb(196,136,55)":"#367c73"}.get(stroke,"#56707b"))
            o.set("stroke-width",style.get("stroke-width","1"))
            if style.get("stroke-dasharray") not in (None,"0","none"):o.set("stroke-dasharray",style["stroke-dasharray"])
        return o
    width=root.get("width","1272").replace("px","");height=root.get("height","745").replace("px","")
    out=tag("svg",{"viewBox":f"0 0 {width} {height}","font-family":"Segoe UI,Arial,sans-serif"})
    for child in root:
        obj=clean(child)
        if obj is not None:out.append(obj)
    return ET.tostring(out,encoding="utf-8"), sorted(refs)

def import_backup(backup,inventory,out):
    out.mkdir(parents=True,exist_ok=True);(out/"drawings").mkdir(exist_ok=True)
    with inventory.open(encoding="utf-8-sig",newline="") as f:
        survey={r["relay_name"]:r for r in csv.DictReader(f)}
    with ZipFile(backup) as z:
        s=xml(z,"ExportHmi_OISERVM/S2K.xml"); h=xml(z,"ExportHmi_OISERVM/hmi.xml"); osi=xml(z,"osicfg.xml")
        labels={t.get("TextId"):next((x.get("Text","") for x in t if x.get("LocaleID")=="1033"),"") for t in s.findall("./Multilingualism/Text")}
        hlabels={t.get("id"):t.get("text1","") for t in h.iter("odMultiText")}
        areas={a.get("AreaNameID"):labels.get(a.get("ShortName"),"") for a in s.findall(".//Topology//AreaName")}
        profiles={p.get("DataPointProfileID"):p for p in s.find("DataPoint") if p.get("DataPointProfileID")}
        alarm_profiles={a.get("AlarmProfileID"):dict(a.attrib) for a in s.findall("./Alarms/AlarmProfile")}
        osi_hosts={a.findtext("AR_Name"):(a.findtext("NetAddr") or "").strip() for a in osi.iter("RemoteAddress")}
        box_checks = {}
        for box in s.findall(".//Interface/ControlBox"):
            ref = box.find("DataObjectRef")
            if ref is not None:
                box_checks.setdefault(ref.get("DataObjectID"), set()).update(
                    c.get("Function") for c in box.findall("FunctionToCheckForSBO") if c.get("Function")
                )
        points=[]
        for n,d in enumerate(sorted(s.iter("DataObject"), key=lambda e:e.get("DataObjectID")),1):
            uid=d.get("DataObjectID"); parts=uid.split(".")
            area=[areas[k] for i in range(1,len(parts)) if (k:=".".join(parts[:i])) in areas]
            section=area[2] if parts[0]=="Site-1" and len(area)>2 else "Station systems"
            bay=area[3] if parts[0]=="Site-1" and len(area)>3 else (area[2] if len(area)>2 else area[-1] if area else "")
            label=labels.get(d.get("ShortName","")) or parts[-1]
            profile=profiles.get(d.get("DataPointProfileID"))
            rules=[]
            for a in d.findall("LocalAlarm"):
                ap=alarm_profiles.get(a.get("AlarmProfileID"),{})
                rules.append({"state":next((v for k,v in a.attrib.items() if k.endswith("State")),""),
                              "profile":a.get("AlarmProfileID",""),"gravity":ap.get("Gravity",""),"delay":ap.get("DifferedDelay",""),"generation":ap.get("AlarmGeneration",""),
                              "clearing":ap.get("AlarmClearingMode",""),"audible":ap.get("Audible")=="1","ruleId":a.get("AlarmID",""),
                              "dependent":a.get("DependentOnDiscordance")!="FALSE"})
            addr=d.get("DataObjectUCA2Address","")
            fc=addr.split("$")[1] if "$" in addr else ""
            p=dict(n=n,id=uid,label=display(label),old=label,bay=display(bay),oldBay=bay,level=section,
                   area=" / ".join(display(i) for i in area),ied=d.get("DataObjectUCA2AssocSrvId",""),
                   address=addr,fc=fc,kind=d.get("DatapointKind",""),index=d.get("Indice",""),report=d.get("DataObjectUCA2AssocRptId",""),
                   profile=d.get("DataPointProfileID",""),unit=labels.get(profile.get("Unit"),"") if profile is not None else "",rules=rules)
            p["class"]=d.get("CommonClass","")
            if fc == "CO":
                actions = []
                for control in d.findall("Control"):
                    label = labels.get(control.get("Label"), "")
                    if label:
                        actions.append({"label":label, "equations":len(control.findall("InterlockingEquation"))})
                p["command"] = {"actions":actions, "checks":sorted(box_checks.get(uid,set()))}
            p["read"]=mapping(p)
            points.append(p)
        byid={p["id"]:p for p in points}
        if len(byid)!=len(points):raise ValueError("Duplicate PACiS point IDs")
        ieds={}
        for idx,device in enumerate(sorted(set(p["ied"] for p in points)|set(survey)),1):
            r=survey.get(device,{});first=osi_hosts.get(device,"");second=r.get("ip_address","")
            valid=[]
            for ip in (first,second):
                try: parsed=ipaddress.IPv4Address(ip)
                except ValueError:continue
                if not (parsed.is_unspecified or parsed.is_multicast) and ip not in valid:valid.append(ip)
            ieds[device]=dict(index=idx,model=r.get("relay_model",""),surveyBay=r.get("bay",""),backupHost=first,surveyHost=second,
                       host=valid[0] if len(valid)==1 else "",port=int(r.get("mms_port") or 102),points=0,readable=0)
        seq=Counter()
        for p in points:
            dev=ieds[p["ied"]];dev["points"]+=1
            if p["read"]:
                dev["readable"]+=1;kind=p["read"]["kind"];key=(p["ied"],kind);seq[key]+=1
                do={"SPS":"Ind","DPS":"Dps","INS":"IntIn","MV":"AnIn"}[kind]+str(seq[key])
                p["mirror"]=f"KGSMONStation/GGIO{dev['index']}.{do}"
        mimics=[]
        for m in h.iter("odMimic"):
            key=m.get("fileName").replace("\\","/");mid=key.rsplit("/",1)[-1]
            source="ExportHmi_OISERVM/"+key+".svg"; x=xml(z,source);svg,refs=drawing(x,byid)
            (out/"drawings"/(mid+".svg")).write_bytes(svg)
            title=hlabels.get(m.get("shortName"),mid).strip()
            titles={"Wnd-1.Mim-6":"Station single-line diagram","Wnd-1.Mim-40":"Station single-line diagram · sheet 2",
                    "Wnd-1.Mim-3":"System architecture","Wnd-1.Mim-1":"Symbol legend","Wnd-1.Mim-20":"Legacy alarm viewer",
                    "Wnd-1.Mim-31":"220 kV Sidheshwar Line 1","Wnd-1.Mim-32":"220 kV Sidheshwar Line 2"}
            mimics.append(dict(id=mid,title=titles.get(mid,display(title)),old=title,refs=refs,geometry=len(svg)>600))
    model=dict(name="Kangsiyali",revision="5.3.124" if ".5.3.124." in backup.name else backup.name,
               source=backup.name,sha256=hashlib.sha256(backup.read_bytes()).hexdigest(),points=points,ieds=ieds,mimics=mimics,
               surveyCount=len(survey),localAlarms=sum(len(p["rules"]) for p in points))
    with gzip.GzipFile(filename=str(out/"station.json.gz"),mode="wb",mtime=0) as f:
        f.write(json.dumps(model,separators=(",",":"),ensure_ascii=False).encode())
    print(f"{len(points)} points, {len(ieds)} inventory names, {len(mimics)} drawings. {sum(bool(p['read']) for p in points)} read mappings.")

if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument("backup",type=Path);ap.add_argument("inventory",type=Path);ap.add_argument("output",type=Path)
    a=ap.parse_args();import_backup(a.backup,a.inventory,a.output)
