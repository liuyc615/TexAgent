import argparse
from uuid import UUID

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import DemoBatch, KnowledgeDocument, KnowledgeVersion
from app.db.session import SessionLocal
from app.services.embeddings import encode_texts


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
        model_name = get_settings().embedding_model
        vectors = encode_texts([f"{doc.title}\n{version.body}" for version, doc in rows])
        if vectors is None:
            raise RuntimeError("本地 BGE 模型不可用。配置 EMBEDDING_MODE=local、EMBEDDING_MODEL_PATH，并安装 local-embeddings 可选依赖")
        for (version, _), vector in zip(rows, vectors, strict=True):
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
