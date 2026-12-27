"""Seed only the verified synthetic specification texts, never modified versions."""
import json
import sqlalchemy as sa
from alembic import op

revision = "20261227_0025"
down_revision = "20261227_0024"
branch_labels = None
depends_on = None

SPECS = {'K01@2': ('JX-220', '纯棉精梳汗布，成分为纯棉，克重 220 克/平方米，门幅 165 厘米。', {'composition': {'value': '纯棉', 'unit': '', 'span': [10, 12], 'quote': '纯棉'}, 'weight_gsm': {'value': 220, 'unit': '克/平方米', 'span': [13, 25], 'quote': '克重 220 克/平方米'}, 'width_cm': {'value': 165, 'unit': '厘米', 'span': [26, 35], 'quote': '门幅 165 厘米'}}), 'K02@1': ('JX-180', '棉氨弹力汗布，95% 棉、5% 氨纶，克重 180 克/平方米，门幅 160 厘米。', {'composition': {'value': '95% 棉、5% 氨纶', 'unit': '', 'span': [7, 18], 'quote': '95% 棉、5% 氨纶'}, 'weight_gsm': {'value': 180, 'unit': '克/平方米', 'span': [19, 31], 'quote': '克重 180 克/平方米'}, 'width_cm': {'value': 160, 'unit': '厘米', 'span': [32, 41], 'quote': '门幅 160 厘米'}}), 'K03@1': ('JX-310', '涤棉斜纹布，65% 涤纶、35% 棉，克重 310 克/平方米，门幅 150 厘米。', {'composition': {'value': '65% 涤纶、35% 棉', 'unit': '', 'span': [6, 18], 'quote': '65% 涤纶、35% 棉'}, 'weight_gsm': {'value': 310, 'unit': '克/平方米', 'span': [19, 31], 'quote': '克重 310 克/平方米'}, 'width_cm': {'value': 150, 'unit': '厘米', 'span': [32, 41], 'quote': '门幅 150 厘米'}}), 'K04@1': ('JX-145', '速干网眼布，成分为全涤，克重 145 克/平方米，门幅 155 厘米。', {'composition': {'value': '全涤', 'unit': '', 'span': [9, 11], 'quote': '全涤'}, 'weight_gsm': {'value': 145, 'unit': '克/平方米', 'span': [12, 24], 'quote': '克重 145 克/平方米'}, 'width_cm': {'value': 155, 'unit': '厘米', 'span': [25, 34], 'quote': '门幅 155 厘米'}}), 'K05@1': ('JX-260', '棉麻平纹布，70% 棉、30% 亚麻，克重 260 克/平方米，门幅 148 厘米。', {'composition': {'value': '70% 棉、30% 亚麻', 'unit': '', 'span': [6, 18], 'quote': '70% 棉、30% 亚麻'}, 'weight_gsm': {'value': 260, 'unit': '克/平方米', 'span': [19, 31], 'quote': '克重 260 克/平方米'}, 'width_cm': {'value': 148, 'unit': '厘米', 'span': [32, 41], 'quote': '门幅 148 厘米'}}), 'K06@1': ('JX-400', '双面摇粒绒，成分为全涤，克重 400 克/平方米，门幅 152 厘米。', {'composition': {'value': '全涤', 'unit': '', 'span': [9, 11], 'quote': '全涤'}, 'weight_gsm': {'value': 400, 'unit': '克/平方米', 'span': [12, 24], 'quote': '克重 400 克/平方米'}, 'width_cm': {'value': 152, 'unit': '厘米', 'span': [25, 34], 'quote': '门幅 152 厘米'}})}


def upgrade():
    for ref, (product, body, facts) in SPECS.items():
        op.get_bind().execute(sa.text("""
            UPDATE knowledge_versions SET category='spec', trust_level='authoritative',
                facts=CAST(:facts AS jsonb)
            WHERE id=:ref AND source_type='template' AND body=:body AND product_id=:product
              AND facts='{}'::jsonb
        """), dict(ref=ref, product=product, body=body, facts=json.dumps(facts)))


def downgrade():
    for ref, (product, body, facts) in SPECS.items():
        op.get_bind().execute(sa.text("""
            UPDATE knowledge_versions SET category=NULL, trust_level='guidance', facts='{}'::jsonb
            WHERE id=:ref AND source_type='template' AND body=:body AND product_id=:product
              AND facts=CAST(:facts AS jsonb)
        """), dict(ref=ref, product=product, body=body, facts=json.dumps(facts)))
