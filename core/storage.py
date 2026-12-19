"""Storage-file cleanup shared by the soccer and rescue file models and the artwork folders."""

import contextlib
import logging
import os

from django.core.files.storage import default_storage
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


def delete_storage_folder_on_commit(folder, label):
    """Delete the files directly in ``folder`` of the default storage, and the folder when the
    storage is a local one, once the current transaction commits. Errors are logged, as in
    ``delete_storage_file_on_commit``."""

    def _delete_folder():
        try:
            _, files = default_storage.listdir(folder)
        except FileNotFoundError:
            return
        try:
            for name in files:
                default_storage.delete(f"{folder}/{name}")
            with contextlib.suppress(NotImplementedError, OSError):
                os.rmdir(default_storage.path(folder))
        except Exception:
            logger.warning("Failed to delete %s folder %r", label, folder, exc_info=True)

    transaction.on_commit(_delete_folder)
