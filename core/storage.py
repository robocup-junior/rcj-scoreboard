"""Storage-file cleanup shared by the soccer and rescue file models."""

import logging

from django.db import transaction

logger = logging.getLogger(__name__)


def delete_storage_file_on_commit(field_file, label):
    """Delete ``field_file``'s storage object once the current transaction
    commits, for ``post_delete`` file receivers. Django never deletes
    FieldFile storage objects on row deletion; deferring to ``on_commit``
    means a rolled-back delete never orphans a restored row's file, and
    storage errors are logged, not raised (an orphaned file is the benign
    failure mode)."""
    if not field_file:
        return
    storage, name = field_file.storage, field_file.name

    def _delete_file():
        try:
            storage.delete(name)
        except Exception:
            logger.warning("Failed to delete %s %r from storage", label, name, exc_info=True)

    transaction.on_commit(_delete_file)
