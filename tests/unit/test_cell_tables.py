import pytest

from app.extraction.cell_tables import cell_tables, parse_cell_request
from app.generation.condition_table_answer import CELL_TABLE_UNVERIFIED, KEY, deliver
from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.retrieval.search import SearchResponse
from tests.unit.test_table_explanation_retention import ARTICLE, Pages

MOORE = (
    'Table I1 Effect of Counterion on the Ionic Cluster Glass Transition Temperature, T,, '
    'counterion TBlC, "C counterion Tg,c, O C Na+ 262 Mn2+ 296 cs+ 258 Mg2+ 308 Zn2+ 267'
)
PENG = (
    'Table 1 Fitted resistance data from the equivalent circuit Electrolyte Before cycle Aer 3rd cycles '
    'R0 Rs + Rct R0 Rs Rct Rs + Rct EE 2.00 56.39 2.16 41.64 15.92 57.56 '
    'EET 2.05 65.88 2.16 49.25 12.10 61.35 FET 2.40 77.78 2.13 25.60 8.75 34.35 FFT 3.73 109.80 2.92 12.28 12.43 24.71'
)
SPRAY = (
    'Table 2 High temperature spray ﬂammability of electrolytes. Electrolyte solvent Ignition Δt (vent-ignition) Burn time (s) '
    'CAR-1 Yes 5 6 CAR-3 Yes <1 36 CAR-HFE-1 No NA NA CAR-HFE-2 No NA NA CAR-HFE-2 No NA NA CAR-HFE-3 No NA NA'
)
MOORE_QUERY = 'По статье Moore (1988): какие температуры стеклования ионных кластеров для Na+ и K+ указаны в таблице II?'
PENG_QUERY = ('По статье Peng (2021): какие отдельные значения Rct для FET приведены в таблице 1 '
              'до циклирования и после трёх предварительных циклов?')
SPRAY_QUERY = 'По статье Nagasubramanian (2011): какие длительности горения для CAR-3 и CAR-HFE-2 указаны в таблице 2?'


@pytest.mark.parametrize(('query', 'source', 'rows', 'missing', 'wrong'), [
    (MOORE_QUERY, MOORE, (('Na⁺', '262'),), ['K⁺'], '258'),
    (PENG_QUERY, PENG, (('FET', '—', '8.75'),), ['Rct до циклирования'], '77,78'),
    (SPRAY_QUERY, SPRAY, (('CAR-3', '36'),), ['CAR-HFE-2'], 'CAR-HFE-2 горел'),
])
@pytest.mark.parametrize('verified', [False, True])
def test_cell_delivery_keeps_confirmed_values_and_replaces_wrong_claims(query, source, rows, missing, wrong, verified):
    evidence = Evidence('E1', ARTICLE, 'chunk', 'Paper', None, 3, 4, 'main_text', source, 1.0, 'offline', {}, {})
    answer = {'query': query, 'status': 'answered', 'metadata': {}, 'answer': wrong, 'claims': [], 'citations': []}
    views = []
    deliver(Pages({(ARTICLE, 4): source if verified else source + '\n' + source}), answer,
            capture_sources(SearchResponse('q', []), [evidence]), {'E1': evidence}, article_id=ARTICLE,
            answer_style='claims', answer_language='ru', provider_abstained=False, table_views=views)
    assert not answer['answer'] or wrong not in answer['answer']
    proof = answer['metadata'][KEY]
    if verified:
        assert proof['status'] == 'partially_assembled_from_verified_sources'
        assert all(any(name in label for label in proof['missing']) for name in missing)
        assert views[0].rows == rows
        assert answer['citations'][0]['pdf_page_url'].endswith('#page=4')
    else:
        assert proof['status'] == CELL_TABLE_UNVERIFIED
        assert answer['status'] == 'insufficient_evidence' and not answer['citations'] and not views


def test_cell_layouts_reject_conflicting_rows_and_changed_headers():
    assert not list(cell_tables(MOORE.replace('Mg2+', 'Mn2+'), 'moore'))
    assert not list(cell_tables(PENG.replace('Before cycle', 'After cycle'), 'peng'))
    assert not list(cell_tables(SPRAY.replace('CAR-HFE-2 No NA NA', 'CAR-HFE-2 Yes 5 6', 1), 'nagasubramanian'))
    parsed, = cell_tables(SPRAY, 'nagasubramanian')
    assert parsed.rows['CAR-3']['delay'] == '<1'
    assert 'before_rct' not in next(cell_tables(PENG, 'peng')).rows['FET']


def test_cell_request_does_not_ignore_extra_requested_scope():
    assert parse_cell_request(PENG_QUERY.replace('FET', 'FET и EET')).samples == ('FET', 'EET')
    assert parse_cell_request(PENG_QUERY.replace('циклов?', 'циклов при 40 °C?')) is None


def test_moore_explanation_cites_both_parts_without_moving_the_numeric_citation():
    reason = ('Changing the counterion associated with the fixed ionic sites causes a dramatic shift in the position of '
              'this high- temperature endotherm.')
    continuation = 'bility to the assignment of the high-temperature peak to a relaxation (glass transition) of the ionic clusters.27'
    table_page = f'{MOORE}\n{continuation}'
    evidence = {item.citation_id: item for item in (
        Evidence('E1', ARTICLE, 'table', 'Paper', None, 4, 5, 'main_text', table_page, 1.0, 'offline', {}, {}),
        Evidence('E2', ARTICLE, 'discussion', 'Paper', None, 3, 4, 'main_text', reason, 1.0, 'offline', {}, {}),
    )}
    query = MOORE_QUERY.replace('указаны', 'приведены') + ' Чем авторы обосновывают связь высокотемпературного пика с ионными кластерами?'
    answer = {'query': query, 'status': 'answered', 'metadata': {}, 'answer': 'test', 'claims': [], 'citations': []}
    deliver(Pages({(ARTICLE, 3): reason, (ARTICLE, 4): table_page}), answer,
            capture_sources(SearchResponse('q', []), list(evidence.values())), evidence, article_id=ARTICLE,
            answer_style='claims', answer_language='ru', provider_abstained=False)
    proof = answer['metadata'][KEY]
    assert proof['explanation_pages'] == [3, 4] and proof['missing'] == ['K⁺ · Температура стеклования ионных кластеров']
    assert answer['claims'][0]['citation_ids'] == ['E1']
    assert answer['claims'][-1]['citation_ids'] == ['E2', 'E1']


@pytest.mark.parametrize(('sample', 'has_row'), [('CAR-HFE-2', True), ('CAR-HFE-9', False)])
def test_spray_distinguishes_reported_na_from_a_missing_sample(sample, has_row):
    evidence = Evidence('E1', ARTICLE, 'table', 'Paper', None, 3, 4, 'main_text', SPRAY, 1.0, 'offline', {}, {})
    query = f'По статье Nagasubramanian (2011): какова длительность горения {sample} по таблице 2?'
    answer = {'query': query, 'status': 'answered', 'metadata': {}, 'answer': 'Подставное значение 0 с.', 'claims': [], 'citations': []}
    deliver(Pages({(ARTICLE, 4): SPRAY}), answer, capture_sources(SearchResponse('q', []), [evidence]),
            {'E1': evidence}, article_id=ARTICLE, answer_style='claims', answer_language='ru', provider_abstained=False)
    assert answer['citations'][0]['pdf_page_url'].endswith('#page=4')
    proof = answer['metadata'][KEY]
    if has_row:
        assert answer['status'] == 'answered' and proof['confirmed_non_ignition'] == [sample]
        assert 'NA' in answer['answer'] and '0 с' not in answer['answer']
    else:
        assert answer['status'] == 'insufficient_evidence' and 'confirmed_non_ignition' not in proof
        assert not answer['claims'] and 'нет строки' in proof['notice']
