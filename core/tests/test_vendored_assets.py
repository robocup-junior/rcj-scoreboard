import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse

pytestmark = pytest.mark.sweep

VENDORED = [
    "vendor/bootstrap/bootstrap.min.css",
    "vendor/bootstrap/bootstrap.bundle.min.js",
    "vendor/sortablejs/Sortable.min.js",
]


@pytest.mark.django_db
def test_base_template_loads_vendored_assets_not_a_cdn(client):
    html = client.get(reverse("core:home")).content.decode()
    assert "cdn.jsdelivr.net" not in html
    for path in VENDORED:
        assert f"/static/{path.rpartition('.')[0]}" in html


@pytest.mark.parametrize("path", VENDORED)
def test_vendored_asset_is_collectable(path):
    assert finders.find(path)
