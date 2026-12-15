import gzip,json,re,time
from datetime import datetime,timedelta
from urllib.request import Request
from urllib.parse import urlencode
import houston_evp as api
from db_backend import connect
TITLE='海柜释放及可提状态监控中心'

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS hou_yard_runs(
      id bigserial PRIMARY KEY, started timestamptz DEFAULT now(), finished timestamptz,
      state text, pages integer DEFAULT 0, total integer DEFAULT 0, payload bytea)""")

def normalize(v):
    f=lambda key:api.field(v,key)
    n=v.get('unitId')
    fac=f('scope.facility_id')
    if not n or not fac or v.get('category')!='IMPRT' or v.get('transitState')!='S40_YARD':
        raise ValueError('响应与在场进口筛选不一致')
    hold=str(f('impediments.impedimentRoad') or '').strip()
    stop=f('stopFlags.stoppedRoad')
    status='受限' if stop is True else '可提' if stop is False and not hold and not f('timestamps.timeOut') else '待核实'
    def flag(pattern):
        return '有限制' if re.search(pattern,hold,re.I) else '未见限制' if stop is False and not hold else '待核实'
    return [n,fac,v.get('line') or '未知','已卸柜' if f('timestamps.timeEcIn') else '在场待核实',
            flag(r'FREIGHT|\bLINE\b|CARRIER'),flag(r'CUSTOMS|\bCBP\b'),status,
            api.local(f('ufvFlex.flexDate02') or v.get('lastFreeDay'),True),
            f('routing.truckingCompanyId') or '',hold,api.local(f('timestamps.timeEcIn')),api.local(f('timestamps.timeIn'))]

def sync():
    with connect(None) as db:
        init(db)
        rid=db.execute("INSERT INTO hou_yard_runs(state) VALUES('运行中') RETURNING id").fetchone()[0]
    rows={};seen=set()
    try:
        creds=api._load()
        if not creds:raise api.LookupFailure('请配置休斯顿港账号')
        token=api._authenticate(*creds)
        params=dict(operator='POHA',predicate='category=IMPRT and transitState=S40_YARD',
          fields='unitId,scope.facility_id,line,category,transitState,stopFlags.stoppedRoad,impediments.impedimentRoad,ufvFlex.flexDate02,lastFreeDay,routing.truckingCompanyId,timestamps.timeEcIn,timestamps.timeIn,timestamps.timeOut')
        for page in range(1,5001):
            req=Request(api.UNITS+'?'+urlencode(params),headers={'Authorization':'Bearer '+token})
            obj=api.fetch(req,'库存')
            batch=obj.get('content')
            if not isinstance(batch,list):raise ValueError('未返回列表')
            for v in batch:
                row=normalize(v)
                rows[tuple(row[:2])]=row
            if page==1 or page%25==0:
                print('progress',page,len(rows),flush=True)
                with connect(None) as db:db.execute('UPDATE hou_yard_runs SET pages=?,total=? WHERE id=?',(page,len(rows),rid))
            cursor=(obj.get('paging') or {}).get('next')
            if not cursor:break
            if cursor in seen:raise ValueError('分页循环')
            seen.add(cursor)
            params['next']=cursor
            time.sleep(.25)
        else:raise ValueError('分页超限')
        if not rows:raise ValueError('未返回在场进口柜，请核查授权')
        blob=gzip.compress(json.dumps(list(rows.values()),ensure_ascii=False).encode())
        with connect(None) as db:
            db.execute("UPDATE hou_yard_runs SET finished=now(),state='完成',pages=?,total=?,payload=? WHERE id=?",(page,len(rows),blob,rid))
            db.execute("UPDATE hou_yard_runs SET payload=NULL WHERE payload IS NOT NULL AND id NOT IN (SELECT id FROM hou_yard_runs WHERE payload IS NOT NULL ORDER BY id DESC LIMIT 3)")
        with connect(None) as db:
            saved=db.execute("SELECT payload FROM hou_yard_runs WHERE id=?",(rid,)).fetchone()[0]
            if len(json.loads(gzip.decompress(bytes(saved))))!=len(rows):raise ValueError('回读不一致')
        print('verified',page,len(rows),sum(r[6]=='可提' for r in rows.values()),sorted(set(r[1] for r in rows.values())))
    except Exception as e:
        msg=str(e)[:120] if isinstance(e,(api.LookupFailure,ValueError)) else type(e).__name__
        with connect(None) as db:db.execute('UPDATE hou_yard_runs SET finished=now(),state=? WHERE id=?',('失败 '+msg,rid))
        raise SystemExit(msg)

if __name__=='__main__':
    from db_backend import _pool,database_url
    try:sync()
    finally:_pool(database_url()).close()
