from collectors.gdelt_contract import admit_gdelt
import sys, types, importlib
from unittest.mock import patch
N='2026-12-24T18:57:00Z'; R='2026-12-24T18:56:00Z'
T='Civilian utility publishes new electricity tariff schedule'
def row(domain='news.example',path='/economy',title=T,seen='20261224T180000Z'):
 return dict(domain=domain,url='https://'+domain+path,title=title,seendate=seen,sourcecountry='United States')
def resp(*rows,receipt=R):return dict(received_at=receipt,payload=dict(articles=list(rows)))
def pair(*rows):return admit_gdelt({'hormuz':resp(*rows),'chips':resp()}, {}, N)
def run():
 o=pair(row()); i,=o['items']; assert o['status']=='ok' and o['coverage_status']=='bounded_sample' and not o['coverage_exhaustive']
 for k in ('published_at','event_at','event_region','ll','impact','independent_source_count'):assert i[k] is None
 assert i['t_kind']=='gdelt_index_seen' and i['received_at']==R and i['country_kind']=='source_country_not_event_location'
 o=admit_gdelt({'chips':resp(*[row(path=f'/{i}',title=f'Neutral economic bulletin number {i} is now available') for i in range(25)])},{'hormuz':'http-429'},N);assert (o['status'],o['coverage_status'],len(o['items']))==('error','partial',25) and o['query_status']['chips']['limit_reached']
 o=admit_gdelt({}, {'hormuz':'http-429','chips':'http-503'},N);assert (o['status'],o['coverage_status'],o['items'])==('error','unavailable',[])
 o=pair();assert o['status']=='ok' and o['event_count'] is None
 o=admit_gdelt({'hormuz':resp(row(path='/economy?article=7&utm_source=x#tracking')),'chips':resp(row(path='/economy?article=7&fbclid=x',seen='20261224T181000Z'),row(path='/economy?article=8',title='Regional budget report sets a different public figure'))},{},N);assert o['duplicate_url_observations']==1 and o['unique_article_urls']==2
 assert next(x for x in o['items'] if x['url'].endswith('article=7'))['topics']==['chips','hormuz']
 o=admit_gdelt({'hormuz':resp(row()),'chips':resp(row(domain='daily.example'))},{},N);assert o['unique_article_urls']==2 and len(o['items'])==1 and o['possible_headline_reprints']==1 and o['items'][0]['independent_source_count'] is None
 o=admit_gdelt({'hormuz':resp(row(title='Market update')),'chips':resp(row(domain='daily.example',title='Market update'))},{},N);assert len(o['items'])==2
 o=admit_gdelt({'hormuz':resp(row()),'chips':resp(row(title='A distinct and conflicting headline for this reference'))},{},N);assert o['status']=='error' and o['conflicting_urls']==1 and not o['items'] and all(v['admitted']==0 for v in o['query_status'].values())
 bad=[row(seen=x) for x in ('20261224T190000Z','20261223T220000Z','20260230T180000Z','20261224B180000Z')]
 bad += [{**row(),'url':u} for u in ('javascript:alert(1)','https://unknown.example/article','https://login@news.example/path','https://news.example:123/path','https://news.example/id%XY','https://news.example/a\\b')]
 bad += [{**row(),'title':'<script>title</script>'},{**row(),'title':'bad\u0001title'}]
 for x in bad:
  o=admit_gdelt({'hormuz':resp(x),'chips':resp(row())},{},N);assert o['status']=='error' and o['invalid_observations']==1 and len(o['items'])==1
 o=pair({**row(),'sourcecountry':None});assert o['items'][0]['source_country'] is None and o['items'][0]['event_region'] is None
 for x in ({'payload':{},'received_at':R},resp(*[row(path=f'/{i}') for i in range(26)]),resp(row(),receipt='2026-12-24T19:00:00Z')):
  o=admit_gdelt({'hormuz':x,'chips':resp()},{},N);assert o['status']=='error' and o['query_status']['hormuz']['error']=='invalid-response'
 req=types.ModuleType('requests')
 with patch.dict(sys.modules,{'requests':req}):feed=importlib.import_module('collectors.map_feed')
 class Limit(Exception):response=types.SimpleNamespace(status_code=429)
 with patch.object(feed,'get',side_effect=[Limit('sensitive detail omitted'),{'articles':[row()]}]) as get,patch.object(feed.time,'sleep') as sleep,patch.object(feed,'now',return_value=N):o=feed.gdelt()
 assert get.call_count==2; sleep.assert_called_once_with(8)
 assert o['status']=='error' and o['query_status']['hormuz']['error']=='http-429' and 'sensitive detail' not in str(o)

import unittest
class GdeltContract(unittest.TestCase):
 def test_admission_and_existing_wrapper(self):run()
if __name__=='__main__':unittest.main()
