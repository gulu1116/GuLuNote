"""Register jobs and ordered note hooks independently of module import order."""

handlers = {}


def load_handlers(*, api=False):
    if handlers and not api:
        return
    from app.modules.ai import automation, documents, service as ai
    from app.modules.assets import service as assets
    from app.modules.notes import history_limit, service as notes
    from app.modules.search import indexing
    from app.modules.tasks import service as tasks
    from app.modules.transfer import service as transfer
    from app.modules.writing import service as writing

    if api:
        from app.modules.captures import inline

        if inline.saved in notes.save_hooks:
            return
        notes.save_hooks[:] = [indexing.index, assets.saved, automation.on_save, inline.saved]
        notes.delete_hooks[:] = [indexing.remove, tasks.note_deleted, assets.deleted, writing.deleted,
                                 documents.cleanup_note, ai.invalidate]
    else:
        notes.save_hooks[:] = [assets.saved, automation.on_save, indexing.index]
        notes.delete_hooks[:] = [assets.deleted, tasks.note_deleted, indexing.remove,
                                 documents.cleanup_note, ai.invalidate, writing.deleted]
    notes.version_hooks[:] = [assets.version]
    handlers.update(
        delete=notes.cleanup, thumbnail=assets.thumbnail, asset_delete=assets.remove,
        history_prune=history_limit.prune, export=transfer.export, pdf_extract=documents.run,
        ai_question=ai.run, ai_analysis=ai.run, ai_auto_prepare=ai.run_prepare,
        ai_auto_apply=automation.run_apply, provider_test=ai.test_provider,
        codex_auth_cleanup=ai.cleanup_codex_auth,
    )
