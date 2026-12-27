import argparse
import math
from uuid import UUID

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import DemoBatch, KnowledgeChunk, KnowledgeDocument, KnowledgeVersion
from app.db.session import SessionLocal
from app.services.embeddings import encode_texts


def prepare_chunks(chunks: list[KnowledgeChunk] | list[KnowledgeVersion], title: str) -> None:
    texts = ["\n".join(s for s in (title, c.section_path, c.text) if s)
             if isinstance(c, KnowledgeChunk) else f"{title}\n{c.body}" for c in chunks]
    vectors = encode_texts(texts)
    if not vectors or len(vectors) != len(chunks) or any(
        len(v) != 512 or not all(map(math.isfinite, v)) or not any(v) for v in vectors
    ):
        raise RuntimeError("本地向量模型不可用或片段编码不完整。")
    for chunk, vector in zip(chunks, vectors, strict=True):
        chunk.embedding = vector
        chunk.embedding_model = get_settings().embedding_model


def index_batch(batch_id: UUID) -> int:
    with SessionLocal() as db:
        batch = db.get(DemoBatch, batch_id)
        if batch is None:
            raise ValueError("演示批次不存在")
        rows = db.execute(
            select(KnowledgeVersion, KnowledgeDocument)
            .join(KnowledgeDocument, (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id) & (KnowledgeDocument.id == KnowledgeVersion.document_id))
            .where(KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.status == "published")
            .order_by(KnowledgeVersion.document_id, KnowledgeVersion.version)
        ).all()
        templates = []
        for version, doc in rows:
            chunks = list(db.scalars(select(KnowledgeChunk).where(
                KnowledgeChunk.batch_id == batch_id, KnowledgeChunk.version_id == version.id,
            ).order_by(KnowledgeChunk.ordinal)))
            if chunks:
                prepare_chunks(chunks, doc.title)
            else:
                templates.append((version, doc))
        model_name = get_settings().embedding_model
        vectors = encode_texts([f"{doc.title}\n{version.body}" for version, doc in templates]) if templates else []
        if vectors is None:
            raise RuntimeError("本地 BGE 模型不可用。配置 EMBEDDING_MODE=local、EMBEDDING_MODEL_PATH，并安装 local-embeddings 可选依赖")
        for (version, _), vector in zip(templates, vectors, strict=True):
            version.embedding = vector
            version.embedding_model = model_name
        db.commit()
        return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="为一个 AI 生成的演示批次建立本地知识向量")
    parser.add_argument("--batch-id", required=True, type=UUID)
    args = parser.parse_args()
    print(f"indexed_versions={index_batch(args.batch_id)}")


if __name__ == "__main__":
    main()
