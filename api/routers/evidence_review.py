"""Source separation and pending scientific-review cards, without writes."""
from fastapi import APIRouter
router=APIRouter(prefix='/api/literature/review',tags=['literature'])


@router.get('/overview')
def overview():
    from src.literature.review_store import overview as read
    return read()


@router.get('/papers/{paper_id}')
def paper_cards(paper_id: str):
    from src.literature.review_store import load_current
    data=load_current()
    cards=[r for r in (data or {}).get('cards', []) if str(r['paper_id'])==paper_id]
    return {'paper_id':paper_id,'cards':cards,'available':data is not None,
            'training_eligible':False,'notice':'自动整理候选，关键配方、身份及图表仍需人工核准。'}
