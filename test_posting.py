import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import posting as p
from posting_state import State
from posting_service import Health,handler

NOW=1800000000.0


def page(n=1,body='Lead <https://example.com|Source> <https://hubspot.com/1|HubSpot>',channel='C0CAL8C08RK',**values):
    raw={'Title':'pipeline:lead:'+str(n),'Status':'Queued','Body':body,'Channel ID':channel,
         'Mention IDs':'U123,U456','Thread TS':'','Message TS':'','Error':'','Not Before':'',**values}
    props={}
    for k,v in raw.items():
        kind='select' if k=='Status' else 'title' if k=='Title' else 'date' if k=='Not Before' else 'rich_text'
        props[k]={'type':kind,kind:({'name':v} if kind=='select' else {'start':v} if kind=='date' and v else None if kind=='date' else [{'text':{'content':v}}])}
    props['Post ID']={'type':'unique_id','unique_id':{'number':n}}
    return {'id':f'00000000-0000-0000-0000-{n:012d}','created_time':'2026-11-23T00:00:00Z',
            'parent':{'data_source_id':p.SOURCE},'properties':props}


class Fake:
    def __init__(self,pages):
        self.pages={x['id']:copy.deepcopy(x) for x in pages};self.messages=[];self.writes=[];self.calls=[]
        self.error=None;self.patch_error=None;self.crash=False;self.after_send=None
    def get(self,id):return copy.deepcopy(self.pages[id])
    def queued(self):return [copy.deepcopy(x) for x in self.pages.values() if p.value(x,'Status')=='Queued']
    def parent(self,n):return next((copy.deepcopy(x) for x in self.pages.values() if p.value(x,'Post ID')==n),None)
    def patch(self,page,props):
        if self.patch_error:raise self.patch_error
        self.writes.append((page['id'],copy.deepcopy(props)))
        for k,v in props.items():self.pages[page['id']]['properties'][k]={'type':next(iter(v)),**copy.deepcopy(v)}
    def find(self,channel,thread,n,now):
        return next((m for m in self.messages if m['channel']==channel and m.get('thread_ts','')==thread and m['text'].endswith('_ref OUT-'+str(n)+'_')),None)
    def existing(self,channel,ts):return next((m for m in self.messages if m['channel']==channel and m['ts']==ts),None)
    def slack(self,method,data):
        self.calls.append((method,copy.deepcopy(data)))
        assert method=='chat.postMessage'
        if self.error:raise self.error
        m=dict(data,ts=f'{int(NOW)}.{len(self.messages)+1:06d}',user=p.BOT)
        self.messages.append(m)
        if self.after_send:self.after_send()
        if self.crash:raise KeyboardInterrupt('Crash after Slack accepted before receipt')
        return m


class PostingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name+'/state.sqlite3')
        self.now=NOW
    def tearDown(self):self.state.db.close();self.tmp.cleanup()
    def setup_box(self,*pages):
        self.remote=Fake(pages);self.box=p.Poster(self.remote,self.state,lambda:self.now);return self.box
    def status(self,n=1):return p.value(self.remote.parent(n),'Status')
    def error(self,n=1):return p.value(self.remote.parent(n),'Error')

    def test_all_channels_verbatim_once_receipt_only(self):
        pages=[page(n+1,channel=c) for n,c in enumerate(sorted(p.CHANNELS))]
        self.setup_box(*pages).poll();self.box.poll()
        self.assertEqual(len(self.remote.messages),8)
        for n,row in enumerate(pages):
            self.assertEqual(self.remote.messages[n]['text'],p.text_for(row))
            self.assertEqual(self.status(n+1),'Posted')
            self.assertIn('<https://hubspot.com/1|HubSpot>',self.remote.messages[n]['text'])
        for _,props in self.remote.writes:
            self.assertLessEqual(set(props),{'Status','Error','Message TS','Permalink','Posted At'})

    def test_channel_failure_does_not_block_later_row(self):
        self.setup_box(page(channel='C_FORBIDDEN'),page(2)).poll()
        self.assertEqual(self.error(),'channel_not_allowed');self.assertEqual(self.status(2),'Posted')
        self.assertEqual(len(self.remote.messages),1)

    def test_notion_request_ids_do_not_block_delivery_but_page_edits_do(self):
        for edit in (False, True):
            with self.subTest(edit=edit):
                a=page(200+int(edit));self.setup_box(a)
                get=self.remote.get;reads=[]
                def fresh(id):
                    result=get(id);reads.append(id)
                    result['request_id']='request-'+str(len(reads))
                    if edit and len(reads)==2:
                        result['properties']['Body']['rich_text'][0]['text']['content']='Changed by Claude'
                    return result
                self.remote.get=fresh
                self.box.poll()
                self.assertEqual(len(self.remote.messages),0 if edit else 1)
                self.box.poll();self.box.poll()
                self.assertEqual(len(self.remote.messages),1)

    def test_mechanical_errors(self):
        for body,error in [('', 'empty_body'),('[link](https://example.com)','markdown_link'),
                           ('<http://example.com|x>','http_link'),('https://example.com/abc...','truncated_url'),
                           ('x'*30001,'body_too_long')]:
            with self.subTest(error=error):
                self.setup_box(page(body=body)).poll();self.assertEqual(self.error(),error);self.assertEqual(self.remote.messages,[])

    def test_invalid_mention_and_thread(self):
        for key,val,error in [('Mention IDs','U123,@channel','bad_mention_ids'),('Thread TS','parent:bad','bad_thread_ts')]:
            self.setup_box(page(**{key:val})).poll();self.assertEqual(self.error(),error)

    def test_parent_wait_then_three_replies_no_backfill(self):
        parent=page(1,**{'Not Before':'2030-01-01T00:00:00Z','Mention IDs':''})
        rows=[page(n,**{'Thread TS':'parent:OUT-1','Mention IDs':''}) for n in (2,3,4)]
        self.setup_box(parent,*rows).poll()
        self.assertEqual(self.remote.messages,[]);self.assertEqual(self.error(2),'')
        self.remote.pages[parent['id']]['properties']['Not Before']={'type':'date','date':None}
        self.box.poll();self.box.poll();self.assertEqual(len(self.remote.messages),4)
        root=self.remote.messages[0]['ts']
        for m in self.remote.messages[1:]:self.assertEqual(m['thread_ts'],root);self.assertNotIn('<@',m['text'])

    def test_cross_channel_parent_fails(self):
        a=page(1,**{'Status':'Posted','Message TS':'1800000000.000001'})
        self.setup_box(a,page(2,channel='C0C7R970C5T',**{'Thread TS':'parent:OUT-1'})).poll()
        self.assertEqual(self.error(2),'parent_channel_mismatch')

    def test_crash_after_send_reopens_persistent_state_adopts_receipt(self):
        self.setup_box(page());self.remote.crash=True
        with self.assertRaises(KeyboardInterrupt):self.box.poll()
        self.state.db.close();self.state=State(self.tmp.name+'/state.sqlite3')
        self.remote.crash=False;self.box=p.Poster(self.remote,self.state,lambda:self.now);self.box.poll()
        self.assertEqual(len(self.remote.messages),1);self.assertEqual(self.status(),'Posted')

    def test_uncertain_send_not_found_is_not_retried(self):
        self.setup_box(page());self.remote.error=p.RemoteError('network_error',True,True)
        self.box.poll();self.remote.error=None;self.now+=4000;self.box.poll()
        self.assertEqual(len(self.remote.calls),1);self.assertEqual(self.status(),'Queued')
        self.assertIn('uncertain_send',self.error())

    def test_rate_limit_retries_later_without_blocking_other_row(self):
        self.setup_box(page());self.remote.error=p.RemoteError('slack_429',True,retry_after=300)
        self.box.poll();self.assertEqual(self.status(),'Queued')
        self.remote.error=None;self.box.poll();self.assertEqual(len(self.remote.calls),1)
        self.now+=301;self.box.poll();self.assertEqual(self.status(),'Posted');self.assertEqual(len(self.remote.messages),1)

    def test_notion_receipt_failure_never_resends(self):
        self.setup_box(page());self.remote.patch_error=p.RemoteError('notion_503',True)
        self.box.poll();self.remote.patch_error=None;self.now+=4000;self.box.poll()
        self.assertEqual(len(self.remote.messages),1);self.assertEqual(self.status(),'Posted')

    def test_never_send_terminal_test_tpa_rows(self):
        rows=[page(i+1,**{'Status':s}) for i,s in enumerate(('Posted','Confirmed','Declined','Cancelled','Failed'))]
        rows += [page(10,Title='pipeline:real TEST title'),page(11,Title='tpa:old')]
        self.setup_box(*rows).poll();self.assertEqual(self.remote.calls,[]);self.assertEqual(self.remote.writes,[])

    def test_invitation_is_plain_text_no_buttons(self):
        self.setup_box(page(Title='Invitation: Colby decision required')).poll()
        self.assertNotIn('blocks',self.remote.messages[0]);self.assertEqual(self.status(),'Posted')

    def test_queued_with_message_ts_never_posts(self):
        a=page(**{'Message TS':'1800000000.000003'})
        self.setup_box(a);self.remote.messages.append({'channel':p.value(a,'Channel ID'),'ts':'1800000000.000003'})
        self.box.poll();self.assertEqual(self.remote.calls,[]);self.assertEqual(self.status(),'Posted')

    def test_cancellation_during_send_is_not_overwritten(self):
        a=page();self.setup_box(a)
        self.remote.after_send=lambda:self.remote.pages[a['id']]['properties'].update(Status={'type':'select','select':{'name':'Cancelled'}})
        self.box.poll();self.box.poll();self.assertEqual(self.status(),'Cancelled');self.assertEqual(len(self.remote.messages),1)
        self.assertEqual(self.remote.writes,[])

    def test_changed_destination_after_send_is_held(self):
        a=page();self.setup_box(a);self.remote.crash=True
        with self.assertRaises(KeyboardInterrupt):self.box.poll()
        self.remote.crash=False
        self.remote.pages[a['id']]['properties']['Channel ID']={'type':'rich_text','rich_text':[{'text':{'content':'C0C7R970C5T'}}]}
        self.box.poll();self.assertEqual(self.status(),'Queued');self.assertEqual(len(self.remote.messages),1)

    def test_old_rows_are_not_skipped_post_id_order(self):
        self.setup_box(page(427),page(375),page(410)).poll()
        self.assertEqual([m['text'].split('_ref OUT-')[1] for m in self.remote.messages],['375_','410_','427_'])

    def test_state_lock_excludes_second_worker(self):
        other=State(self.tmp.name+'/state.sqlite3')
        try:
            with self.state.exclusive():
                with self.assertRaises(BlockingIOError):
                    with other.exclusive():pass
        finally:other.db.close()

    def test_guide_changes_have_no_runtime_path(self):
        with patch.dict(os.environ,{'INTAKE_ALIGNMENT_ENABLED':'true','GUIDE_VERSION':'new-unapproved'}):
            self.setup_box(page()).poll()
        self.assertEqual(self.status(),'Posted')
        import ast
        for name in ('posting.py','posting_service.py','posting_state.py','service.py'):
            tree=ast.parse(Path(__file__).with_name(name).read_text())
            imports=[n.module for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)]+[x.name for n in ast.walk(tree) if isinstance(n,ast.Import) for x in n.names]
            self.assertFalse(set(imports)&{'review','intake','outbox','intake_alignment','automation_ledger','screening'})


class RemoteTests(unittest.TestCase):
    def test_paginated_search_exact_id(self):
        r=p.Remote('fake','fake');calls=[]
        def slack(method,args):
            calls.append(args)
            if len(calls)==1:return {'ok':True,'messages':[{'user':p.BOT,'text':'x\n_ref OUT-10_','ts':'1800000000.000010'}], 'response_metadata':{'next_cursor':'next'}}
            return {'ok':True,'messages':[{'user':p.BOT,'text':'x\n_ref OUT-1_','ts':'1800000000.000001'}]}
        r.slack=slack
        self.assertEqual(r.find('C0CAL8C08RK','',1,NOW)['ts'],'1800000000.000001')
        self.assertEqual(calls[1]['cursor'],'next')

    def test_incomplete_history_fails_closed(self):
        r=p.Remote('fake','fake');r.slack=lambda *a:{'ok':True,'messages':[],'has_more':True}
        with self.assertRaises(p.RemoteError):r.find('C0CAL8C08RK','',1,NOW)

    def test_old_parent_thread_searched(self):
        r=p.Remote('fake','fake');seen=[]
        r.slack=lambda method,args:seen.append((method,args)) or {'ok':True,'messages':[]}
        r.find('C0CAL8C08RK','1700000000.000001',1,NOW)
        self.assertEqual(seen[0][0],'conversations.replies');self.assertNotIn('oldest',seen[0][1])

    def test_no_intake_or_business_writes(self):
        r=p.Remote('fake','fake')
        bad=page();bad['parent']['data_source_id']='ffecfb43-625c-42c6-a6af-1f8951641bba'
        with self.assertRaises(ValueError):r.patch(bad,{'Status':{}})
        for field in ('Decision','Confirmed By','Intake Stage','Forward To'):
            with self.assertRaises(ValueError):r.patch(page(),{field:{}})
        for method in ('reactions.add','chat.update','chat.delete','conversations.open'):
            with self.assertRaises(ValueError):r.slack(method,{})

    def test_slack_listener_removed(self):
        from http.server import ThreadingHTTPServer
        import threading,urllib.request,urllib.error
        server=ThreadingHTTPServer(('127.0.0.1',0),handler(Health()))
        t=threading.Thread(target=server.serve_forever);t.start()
        try:
            req=urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+'/slack/events',data=b'{"event":{"channel":"C0BQKEQLSKH"}}')
            with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(req)
            self.assertEqual(e.exception.code,410)
        finally:server.shutdown();server.server_close();t.join()

    def test_stall_readiness_and_recovery(self):
        now=[NOW];h=Health(lambda:now[0]);h.update({'waiting':1,'oldest':NOW-10000,'sent':0,'errors':[]})
        now[0]+=15000;h.update({'waiting':1,'oldest':NOW-10000,'sent':0,'errors':[]})
        self.assertIn('delivery_stalled',h.snapshot()['reasons'])
        h.update({'waiting':0,'oldest':None,'sent':1,'errors':[]});self.assertTrue(h.snapshot()['ready'])


if __name__=='__main__':unittest.main()
