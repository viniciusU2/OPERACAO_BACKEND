"""Reindexa os trechos RAG da Central de Consulta Operacional.

Regera os trechos dos documentos (com referência de página extraída do PDF,
quando houver) e dos guias, calculando os embeddings locais usados na busca
híbrida (lexical + semântica).

Uso:
    python -m scripts.reindexar_rag_consulta
    python -m scripts.reindexar_rag_consulta --dry-run
    python -m scripts.reindexar_rag_consulta --codigos IO-PM.SENE,RO-EP.BR.01
    python -m scripts.reindexar_rag_consulta --limite 10
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))


def _estatisticas_origem(db, origem_tipo: str, origem_id: int) -> tuple[int, int, int]:
    from sqlalchemy import case, func

    from consulta_operacional import service
    from consulta_operacional.models import ConsultaRagTrecho

    total, com_pagina, com_embedding = (
        db.query(
            func.count(ConsultaRagTrecho.id_trecho),
            func.coalesce(
                func.sum(
                    case(
                        (
                            ConsultaRagTrecho.pagina_inicio.isnot(None),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            ConsultaRagTrecho.embedding_modelo
                            == service.EMBEDDING_MODELO,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .filter(
            ConsultaRagTrecho.origem_tipo == origem_tipo,
            ConsultaRagTrecho.origem_id == origem_id,
        )
        .one()
    )
    return int(total or 0), int(com_pagina or 0), int(com_embedding or 0)


def reindexar(
    codigos: list[str] | None = None,
    limite: int | None = None,
    dry_run: bool = False,
    incluir_guias: bool = True,
    log=print,
) -> dict:
    import scripts._bootstrap  # noqa: F401  (carrega todos os modelos ORM)
    from consulta_operacional import migracoes, service
    from consulta_operacional.models import ConsultaDocumento, ConsultaGuia
    from database import SessionLocal

    inicio = time.perf_counter()
    db = SessionLocal()
    try:
        migracoes.aplicar_migracoes(db)
        alvo = {
            str(codigo).strip().upper()
            for codigo in (codigos or [])
            if str(codigo).strip()
        }
        documentos = (
            db.query(ConsultaDocumento)
            .order_by(ConsultaDocumento.codigo.asc())
            .all()
        )
        if alvo:
            documentos = [
                doc for doc in documentos if (doc.codigo or "").strip().upper() in alvo
            ]
        if limite is not None and limite > 0:
            documentos = documentos[:limite]
        guias = []
        if incluir_guias and not alvo:
            guias = db.query(ConsultaGuia).order_by(ConsultaGuia.id_guia.asc()).all()

        resumo = {
            "documentos": 0,
            "guias": 0,
            "trechos": 0,
            "com_pagina": 0,
            "com_embedding": 0,
            "falhas": 0,
        }
        log(
            f"Reindexação RAG: {len(documentos)} documento(s) e "
            f"{len(guias)} guia(s); modelo={service.EMBEDDING_MODELO}"
            f"{' (dry-run)' if dry_run else ''}."
        )
        if dry_run:
            for doc in documentos:
                log(f"[dry-run] documento: {doc.codigo} — {doc.titulo}")
            for guia in guias:
                log(f"[dry-run] guia: {guia.titulo}")
            return resumo

        for doc in documentos:
            inicio_doc = time.perf_counter()
            try:
                service.atualizar_trechos_documento(db, doc)
                db.commit()
            except Exception as exc:
                db.rollback()
                resumo["falhas"] += 1
                log(f"[falha] {doc.codigo}: {type(exc).__name__}: {exc}")
                continue
            total, com_pagina, com_embedding = _estatisticas_origem(
                db, "DOCUMENTO", doc.id_documento
            )
            resumo["documentos"] += 1
            resumo["trechos"] += total
            resumo["com_pagina"] += com_pagina
            resumo["com_embedding"] += com_embedding
            log(
                f"[documento] {doc.codigo}: {total} trecho(s), "
                f"{com_pagina} com página, {com_embedding} com embedding "
                f"({time.perf_counter() - inicio_doc:.2f}s)"
            )

        for guia in guias:
            try:
                service.atualizar_trechos_guia(db, guia)
                db.commit()
            except Exception as exc:
                db.rollback()
                resumo["falhas"] += 1
                log(f"[falha] guia {guia.id_guia}: {type(exc).__name__}: {exc}")
                continue
            total, com_pagina, com_embedding = _estatisticas_origem(
                db, "GUIA", guia.id_guia
            )
            resumo["guias"] += 1
            resumo["trechos"] += total
            resumo["com_pagina"] += com_pagina
            resumo["com_embedding"] += com_embedding
            log(
                f"[guia] {guia.titulo}: {total} trecho(s), "
                f"{com_embedding} com embedding"
            )

        service.invalidar_cache_embeddings_rag()
        log(
            "Resumo: documentos={documentos}, guias={guias}, trechos={trechos}, "
            "com_pagina={com_pagina}, com_embedding={com_embedding}, "
            "falhas={falhas} ({tempo:.2f}s)".format(
                **resumo, tempo=time.perf_counter() - inicio
            )
        )
        return resumo
    finally:
        db.close()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--codigos",
        default="",
        help="Lista de códigos de documento separados por vírgula.",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=None,
        help="Processa no máximo N documentos.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Lista o que seria reindexado sem gravar no banco.",
    )
    parser.add_argument(
        "--sem-guias",
        action="store_true",
        help="Não reindexa os guias (apenas documentos).",
    )
    args = parser.parse_args()
    codigos = [c.strip() for c in args.codigos.split(",") if c.strip()]
    resultado = reindexar(
        codigos=codigos or None,
        limite=args.limite,
        dry_run=args.dry_run,
        incluir_guias=not args.sem_guias,
    )
    if resultado.get("falhas"):
        sys.exit(1)


if __name__ == "__main__":
    main()
