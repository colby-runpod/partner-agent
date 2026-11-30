"""Outbox-only transport. No guide, intake, scoring, summaries or Slack listeners."""
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SOURCE = 'b9f3d371-6c3b-47f5-880a-47342ae69456'
BOT = 'U0C7372ET45'
CHANNELS = frozenset(('C0C7R970C5T','C0CAL8C08RK','C0CAKA6PW8K','C0CCQ9311D2',
                      'C0CCBS9NU2V','C0CD3M1QG4U','C0C7HG8KYFL','C0CARSDJ4H0'))
TS = re.compile(r'\d{10}\.\d{6}')
BACKOFF = (60, 120, 300, 600, 1800)


def value(page, name):
    p = page.get('properties', {}).get(name, {})
    kind = p.get('type')
    if kind in ('title','rich_text'):
        return ''.join(x.get('plain_text', x.get('text', {}).get('content','')) for x in p.get(kind, []))
    if kind == 'select': return (p.get(kind) or {}).get('name','')
    if kind == 'date': return (p.get(kind) or {}).get('start','')
    if kind == 'unique_id': return (p.get(kind) or {}).get('number')
    return p.get(kind, '') or ''


def rich(text):
    return {'rich_text': [{'type':'text','text':{'content':text[:1900]}}] if text else []}


def timestamp(text):
    parsed = dt.datetime.fromisoformat(text.replace('Z','+00:00'))
    if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def eligible(page):
    title = value(page, 'Title')
    return (not page.get('archived') and not page.get('in_trash') and
            value(page,'Status') == 'Queued' and 'TEST' not in title.upper() and
            title.startswith(('pipeline:', 'Invitation:', 'weekly-update')))


def text_for(page):
    mentions = value(page,'Mention IDs')
    prefix = ' '.join('<@'+x.strip()+'>' for x in mentions.split(','))+'\n' if mentions else ''
    return prefix + value(page,'Body') + '\n_ref OUT-' + str(value(page,'Post ID')) + '_'


def validate(page):
    if value(page,'Channel ID') not in CHANNELS: return 'channel_not_allowed'
    body = value(page,'Body')
    if not body.strip(): return 'empty_body'
    if re.search(r'\[[^\]\n]*\]\(\S+?\)',body): return 'markdown_link'
    if re.search(r'http://', body, re.I): return 'http_link'
    if re.search(r'https://[^\s<>|]*(?:\.\.\.|…)',body): return 'truncated_url'
    mentions = value(page,'Mention IDs')
    if mentions and not re.fullmatch(r'U[A-Z0-9]+(?:\s*,\s*U[A-Z0-9]+)*',mentions): return 'bad_mention_ids'
    thread = value(page,'Thread TS')
    if thread and not (TS.fullmatch(thread) or re.fullmatch(r'parent:OUT-[1-9]\d*',thread)): return 'bad_thread_ts'
    if not isinstance(value(page,'Post ID'),int) or value(page,'Post ID') < 1: return 'bad_post_id'
    # Reject rather than silently truncate or create unreceipted continuations.
    if len(text_for(page)) > 30000: return 'body_too_long'
    return ''


class RemoteError(Exception):
    def __init__(self, reason, transient=False, ambiguous=False, retry_after=0):
        super().__init__(reason)
        self.reason, self.transient, self.ambiguous, self.retry_after = reason,transient,ambiguous,retry_after


class Remote:
    def __init__(self, notion_token=None, slack_token=None):
        self.notion_token = notion_token or os.environ['NOTION_TOKEN']
        self.slack_token = slack_token or os.environ['SLACK_BOT_TOKEN']

    def request(self, url, token, method='GET', payload=None, notion=False, sending=False):
        headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}
        if notion: headers['Notion-Version']='2025-09-03'
        req=urllib.request.Request(url,method=method,headers=headers,
                                   data=json.dumps(payload).encode() if payload is not None else None)
        try:
            with urllib.request.urlopen(req,timeout=20) as response: data=json.load(response)
        except urllib.error.HTTPError as e:
            transient=e.code==429 or e.code>=500
            raise RemoteError(('notion_' if notion else 'slack_')+str(e.code),transient,
                              sending and e.code>=500,int(e.headers.get('Retry-After','0') or 0)) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise RemoteError('network_error',True,sending) from None
        if not notion and not data.get('ok'):
            reason=data.get('error','unknown_error')
            transient=reason in ('ratelimited','internal_error','fatal_error','service_unavailable','request_timeout')
            raise RemoteError('slack_'+reason,transient,sending and transient and reason!='ratelimited')
        return data

    def notion(self, method, path, payload=None):
        return self.request('https://api.notion.com/v1/'+path,self.notion_token,method,payload,notion=True)

    def query(self, filter_):
        cursor=None
        while True:
            body={'filter':filter_,'page_size':100}
            if cursor: body['start_cursor']=cursor
            result=self.notion('POST','data_sources/'+SOURCE+'/query',body)
            yield from result.get('results',[])
            if not result.get('has_more'):break
            cursor=result.get('next_cursor')
            if not cursor:raise RemoteError('incomplete_notion_query',True)

    def queued(self):
        return list(self.query({'property':'Status','select':{'equals':'Queued'}}))

    def get(self, id): return self.notion('GET','pages/'+str(uuid.UUID(id)))

    def parent(self, number):
        rows=list(self.query({'property':'Post ID','unique_id':{'equals':number}}))
        return rows[0] if len(rows)==1 else None

    def patch(self, page, properties):
        # Refuse any write except the known source and transport fields.
        parent=page.get('parent',{})
        if parent.get('data_source_id','').replace('-','') != SOURCE.replace('-',''):
            raise ValueError('Outbox write boundary violated')
        if not set(properties) <= {'Status','Error','Message TS','Permalink','Posted At'}:
            raise ValueError('Transport fields only')
        return self.notion('PATCH','pages/'+str(uuid.UUID(page['id'])),{'properties':properties})

    def slack(self, method, payload):
        if method=='chat.postMessage':
            if payload.get('channel') not in CHANNELS:raise ValueError('Channel write boundary violated')
            return self.request('https://slack.com/api/'+method,self.slack_token,'POST',payload,sending=True)
        if method not in ('auth.test','conversations.history','conversations.replies'):
            raise ValueError('Slack method not allowed')
        return self.request('https://slack.com/api/'+method+'?'+urllib.parse.urlencode(payload),self.slack_token)

    def verify(self):
        identity=self.slack('auth.test',{})
        if identity.get('user_id')!=BOT:raise ValueError('Wrong Slack bot identity')
        if identity.get('team_id')!=os.environ.get('SLACK_TEAM_ID','T06F03V8NUQ'):raise ValueError('Wrong Slack workspace')

    def messages(self, method, channel, **kw):
        cursor=None
        while True:
            args={'channel':channel,'limit':100,**kw}
            if cursor:args['cursor']=cursor
            data=self.slack(method,args)
            yield from data.get('messages',[])
            cursor=data.get('response_metadata',{}).get('next_cursor')
            if not cursor:
                if data.get('has_more'):raise RemoteError('incomplete_slack_history',True)
                break

    def find(self, channel, thread, number, now):
        footer=re.compile(r'(?:^|\n)_ref OUT-'+str(number)+r'_\s*$')
        # Direct thread lookup covers replies to parents older than seven days.
        messages=self.messages('conversations.replies',channel,ts=thread) if thread else self.messages(
            'conversations.history',channel,oldest=str(now-7*86400),inclusive='true')
        matches=[]
        for m in messages:
            if m.get('user')==BOT and footer.search(m.get('text','')):
                matches.append(m)
        if len(matches)>1:raise RemoteError('duplicate_receipts_found')
        return matches[0] if matches else None

    def existing(self, channel, ts):
        data=self.slack('conversations.replies',{'channel':channel,'ts':ts,'limit':1})
        return next((m for m in data.get('messages',[]) if m.get('ts')==ts and m.get('user')==BOT),None)


class Poster:
    def __init__(self, remote, state, clock=time.time):
        self.remote,self.state,self.clock=remote,state,clock

    def receipt(self,page,ts):
        if not TS.fullmatch(ts):raise RemoteError('invalid_receipt')
        current=self.remote.get(page['id'])
        if not eligible(current): return
        if value(current,'Channel ID')!=value(page,'Channel ID'):raise RemoteError('receipt_channel_changed')
        self.remote.patch(current,{'Status':{'select':{'name':'Posted'}},'Message TS':rich(ts),
            'Permalink':{'url':'https://runpod-team.slack.com/archives/'+value(page,'Channel ID')+'/p'+ts.replace('.','')},
            'Posted At':{'date':{'start':dt.datetime.fromtimestamp(float(ts),dt.timezone.utc).isoformat()}},'Error':rich('')})

    def fail(self,page,code):
        self.remote.patch(page,{'Status':{'select':{'name':'Failed'}},'Error':rich(code)})

    def process(self,page):
        page=self.remote.get(page['id'])
        if not eligible(page):return
        key=page['id'];saved=self.state.get(key);now=self.clock()
        if saved.get('next_attempt',0)>now:return
        before=value(page,'Not Before')
        if before:
            try:
                if timestamp(before)>now:return
            except ValueError:
                self.fail(page,'bad_not_before');return
        channel=value(page,'Channel ID')
        if channel not in CHANNELS:self.fail(page,'channel_not_allowed');return
        # Existing receipt is authoritative: never send a row with Message TS.
        if saved.get('channel') and saved['channel']!=channel:
            self.remote.patch(page,{'Error':rich('uncertain_send: destination_changed; reconciliation required')});return
        ts=value(page,'Message TS') or saved.get('ts')
        if ts:
            if not TS.fullmatch(ts):self.fail(page,'invalid_receipt');return
            if value(page,'Message TS') and not saved.get('ts') and not self.remote.existing(channel,ts):
                self.fail(page,'receipt_not_found');return
            self.receipt(page,ts);self.state.put(key,{'ts':ts,'state':'posted'});return
        thread=value(page,'Thread TS')
        if thread.startswith('parent:OUT-'):
            if not re.fullmatch(r'parent:OUT-[1-9]\d*',thread):self.fail(page,'bad_thread_ts');return
            parent=self.remote.parent(int(thread.split('-')[-1]))
            if not parent or value(parent,'Status')!='Posted':return
            if value(parent,'Channel ID')!=channel:self.fail(page,'parent_channel_mismatch');return
            thread=value(parent,'Message TS')
            if not TS.fullmatch(thread):self.fail(page,'bad_thread_ts');return
        elif thread and not TS.fullmatch(thread):self.fail(page,'bad_thread_ts');return
        fingerprint=hashlib.sha256(json.dumps([channel,thread,text_for(page)],ensure_ascii=False).encode()).hexdigest()
        if saved.get('fingerprint') and saved['fingerprint']!=fingerprint:
            self.remote.patch(page,{'Error':rich('uncertain_send: row_changed; reconcile before retry')});return
        previous=self.remote.find(channel,thread,value(page,'Post ID'),now)
        if previous:
            self.state.put(key,{'ts':previous['ts'],'state':'sent'})
            self.receipt(page,previous['ts']);self.state.put(key,{'ts':previous['ts'],'state':'posted'});return
        if saved.get('state')=='sending':
            # A negative history lookup cannot prove a timed-out write did not land.
            self.remote.patch(page,{'Error':rich('uncertain_send: no receipt found; reconciliation required')});return
        error=validate(page)
        if error:self.fail(page,error);return
        # Re-read immediately before send; cancellation and edits never authorize stale sends.
        current=self.remote.get(key)
        # Notion returns a fresh request_id on every read. It is response metadata,
        # not a page edit; keep every other field in the final stale-send check.
        if {k:v for k,v in current.items() if k!='request_id'} != {k:v for k,v in page.items() if k!='request_id'}:return
        self.state.put(key,{'state':'sending','fingerprint':fingerprint,'since':now,'channel':channel})
        self.state.check()  # Lost session/lock terminates worker; no silent reconnect.
        try:
            result=self.remote.slack('chat.postMessage',{'channel':channel,'text':text_for(page),
                'unfurl_links':False,'unfurl_media':False,'parse':'none',
                **({'thread_ts':thread} if thread else {})})
        except RemoteError as e:
            if not e.ambiguous:self.state.put(key,{'state':'retry','attempt':saved.get('attempt',0),'first_failure':saved.get('first_failure',now)})
            raise
        ts=result.get('ts','')
        if not TS.fullmatch(ts):raise RemoteError('invalid_send_response',True,True)
        self.state.put(key,{'state':'sent','ts':ts,'channel':channel})
        self.receipt(page,ts)
        self.state.put(key,{'state':'posted','ts':ts,'channel':channel})

    def poll(self):
        pages=self.remote.queued()
        # IDs are monotonic; dependencies may require the next cycle if created out of order.
        pages.sort(key=lambda p:(value(p,'Post ID') or 0,p.get('created_time','')))
        errors=[];waiting=0;sent=0;oldest=None
        for page in pages:
            if not eligible(page):continue
            before=value(page,'Not Before')
            try:future=bool(before and timestamp(before)>self.clock())
            except ValueError:future=False
            if not future:
                waiting+=1
                try:oldest=min(oldest or self.clock(),timestamp(page['created_time']))
                except (ValueError,KeyError):pass
            try:
                self.process(page)
                if self.state.get(page['id']).get('state')=='posted':sent+=1
            except RemoteError as e:
                errors.append(e.reason)
                saved=self.state.get(page['id'])
                # Retain an ambiguous send fence or confirmed Slack receipt across API errors.
                attempt=saved.get('attempt',0)+1
                saved.update(attempt=attempt,next_attempt=self.clock()+max(e.retry_after,BACKOFF[min(attempt-1,len(BACKOFF)-1)]),
                             first_failure=saved.get('first_failure',self.clock()))
                self.state.put(page['id'],saved)
                try:
                    current=self.remote.get(page['id'])
                    if not eligible(current):continue
                    if e.transient or saved.get('state') in ('sending','sent'):
                        self.remote.patch(current,{'Error':rich('slack_retry_pending: '+e.reason)})
                    else:self.fail(current,e.reason)
                except RemoteError:pass  # A broken Notion write must not abort unrelated rows.
        return {'waiting':max(0,waiting-sent),'oldest':oldest,'sent':sent,'errors':errors}
