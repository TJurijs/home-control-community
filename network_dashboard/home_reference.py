"""Fixed, owner-maintained installation references; no arbitrary file access."""
import json
from pathlib import Path


INSTALLATION = {
    'title': 'Heating installation',
    'confirmed': [],
    'unresolved': ['Confirm the model, circuit assignments, phase wiring and limits with the owner.'],
    'sources': [{'id':'hm-split-manual', 'title':'Optional local manual'}],
}


def reference(data_dir, document='installation', page=None, query=None):
    if document=='installation':
        if page is not None or query:raise ValueError('Choose the manual to search pages.')
        path=Path(data_dir)/'references/installation.json'
        if not path.is_file():return INSTALLATION
        if path.stat().st_size>32000:raise ValueError('Installation notes too large.')
        info=json.loads(path.read_text(encoding='utf-8'))
        return {k:info.get(k,v) for k,v in INSTALLATION.items()}
    if document!='hm-split-manual':raise ValueError('Unknown reference document.')
    if page is not None and (type(page) is not int or not 1<=page<=500):raise ValueError('Invalid manual page.')
    if query is not None and (not isinstance(query,str) or not 2<=len(query)<=120):raise ValueError('Search using 2–120 characters.')
    path=Path(data_dir)/'references/hm-split-manual.json'
    if not path.is_file():return {'available':False,'message':'The owner manual has not been installed.'}
    if path.stat().st_size>4_000_000:raise ValueError('Reference exceeds the document limit.')
    document_data=json.loads(path.read_text(encoding='utf-8'))
    pages=document_data['pages']
    if page is not None:pages=[p for p in pages if p['pdf_page']==page]
    if query:pages=[p for p in pages if query.casefold() in p['text'].casefold()]
    if page is None and not query:pages=[]
    return {**{k:v for k,v in document_data.items() if k!='pages'},'matching_pages':len(pages),
            'pages':[{**p,'text':p['text'][:16000]} for p in pages[:3]],
            'instructions':'Search a term, then request a PDF page to read its complete context. PDF page numbers may differ from printed page numbers.'}
