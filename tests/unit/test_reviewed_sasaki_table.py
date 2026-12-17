import pytest

from app.extraction.reviewed_sasaki_table import parse_viscosity_request, reviewed_viscosity_table
from app.generation.condition_table_answer import ABSENT, CELL_TABLE_UNVERIFIED, KEY, deliver
from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.retrieval.search import SearchResponse
from tests.unit.test_table_explanation_retention import ARTICLE, Pages

CAPTION = ('Table 6\nPhysical properties of solvents (25℃)\nSolvent\nStructure\nM. W.\nDielectric\nViscosity\n'
           'Density\nconstant\n/cP')
EXPLANATION = ('In addition, the viscosities of TFDMC and ETFEC with higher molecular weights compared to DFDMC and '
               'EDFEC are also lower than those of DFDMC and EDFEC. This fact seems to be the decrease of polarity '
               'and molecular interaction in TFDMC and ETFEC due to the steric hindrance by introduction of two fluorine '
               'atoms into the same groups.')
MIXED = 'По статье Sasaki [Название: Sasaki 2007] (2007): какие вязкости DFDMC и EC при 25 °C указаны в таблице 6?'


@pytest.mark.parametrize(('query', 'status', 'rows', 'missing', 'notice'), [
    (MIXED, 'partially_assembled_from_verified_sources', (('DFDMC', '1.36'),), ['EC при 25 °C'],
     'Строка EC в таблице 6 относится к 40 °C'),
    (MIXED.replace('25 °C', '40 °C'), 'partially_assembled_from_verified_sources', (('EC', '1.9'),),
     ['DFDMC при 40 °C'], 'Строка DFDMC в таблице 6 относится к 25 °C'),
    (MIXED.replace('DFDMC и ', ''), ABSENT, (), ['EC при 25 °C'], 'Строка EC в таблице 6 относится к 40 °C'),
    (MIXED.replace('DFDMC и EC', 'DFDMC и FEC'), 'partially_assembled_from_verified_sources', (('DFDMC', '1.36'),),
     ['FEC при 25 °C'], 'по проверенным строкам таблицы 6 не подтверждена'),
])
def test_reviewed_image_cells_follow_row_temperature(query, status, rows, missing, notice):
    evidence = Evidence('E1', ARTICLE, 'chunk', 'Paper', None, 11, 12, 'main_text', CAPTION, 1.0, 'offline', {}, {})
    answer = {'query': query, 'status': 'answered', 'metadata': {}, 'answer': 'Ошибочное утверждение', 'claims': [], 'citations': []}
    views = []
    deliver(Pages({(ARTICLE, 12): CAPTION}), answer, capture_sources(SearchResponse('q', []), [evidence]),
            {'E1': evidence}, article_id=ARTICLE, answer_style='claims', answer_language='ru', provider_abstained=False,
            table_views=views, original_pdf_sha256=reviewed_viscosity_table().pdf_sha256)
    proof = answer['metadata'][KEY]
    assert proof['status'] == status and proof['missing'] == missing
    assert answer['citations'][0]['pdf_page_url'].endswith('#page=12')
    assert answer['citations'][0]['text'] == CAPTION
    if rows:
        assert views[0].rows == rows and notice in answer['answer']
    else:
        assert not views and not answer['claims'] and notice in proof['notice']


@pytest.mark.parametrize(('matching_revision', 'page'), [(False, 12), (True, 11)])
def test_reviewed_image_cells_require_matching_revision_and_original_caption_page(matching_revision, page):
    evidence = Evidence('E1', ARTICLE, 'chunk', 'Paper', None, 11, 12, 'main_text', CAPTION, 1.0, 'offline', {}, {})
    answer = {'query': MIXED, 'status': 'answered', 'metadata': {}, 'answer': 'Ошибочное утверждение', 'claims': [], 'citations': []}
    checksum = reviewed_viscosity_table().pdf_sha256 if matching_revision else '0' * 64
    deliver(Pages({(ARTICLE, page): CAPTION}), answer, capture_sources(SearchResponse('q', []), [evidence]),
            {'E1': evidence}, article_id=ARTICLE, answer_style='claims', answer_language='ru', provider_abstained=False,
            original_pdf_sha256=checksum)
    assert answer['metadata'][KEY]['status'] == CELL_TABLE_UNVERIFIED
    assert answer['status'] == 'insufficient_evidence' and not answer['claims'] and not answer['citations']


def test_reviewed_sasaki_request_respects_table_number_and_quantity():
    assert parse_viscosity_request(MIXED).samples == ('DFDMC', 'EC')
    assert parse_viscosity_request(MIXED.replace('таблице 6?', 'таблице 2?')) is None
    assert parse_viscosity_request(MIXED.replace('вязкости', 'плотности')) is None


def test_explanation_and_table_from_one_chunk_link_to_distinct_original_pages():
    evidence = Evidence('E1', ARTICLE, 'chunk', 'Paper', None, 11, 13, 'main_text', f'{CAPTION}\n{EXPLANATION}',
                        1.0, 'offline', {}, {})
    sources = capture_sources(SearchResponse('q', []), [evidence])
    question = MIXED.replace('и EC', 'и TFDMC').replace('6?', '6 и как авторы объясняют меньшую вязкость TFDMC?')
    answer = {'query': question, 'status': 'insufficient_evidence', 'metadata': {}, 'claims': [], 'citations': []}
    deliver(Pages({(ARTICLE, 12): CAPTION, (ARTICLE, 13): EXPLANATION}), answer, sources, {'E1': evidence},
            article_id=ARTICLE, answer_style='claims', answer_language='ru', provider_abstained=True,
            original_pdf_sha256=reviewed_viscosity_table().pdf_sha256)
    table, discussion = answer['citations']
    assert table['pdf_page_url'].endswith('#page=12') and discussion['pdf_page_url'].endswith('#page=13')
    assert discussion['text'] == EXPLANATION and sources[discussion['citation_id']].matches(discussion)
    assert answer['claims'][-1]['citation_ids'] == [discussion['citation_id']]
