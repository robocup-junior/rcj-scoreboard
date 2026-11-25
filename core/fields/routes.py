"""Route names of the two Fields pages: one league's, and the tournament-level one."""

FIELD_ROUTES = {
    False: {
        "list": "tournament:field_list",
        "create": "tournament:field_create",
        "detail": "tournament:field_detail",
        "edit": "tournament:field_edit",
        "delete": "tournament:field_delete",
    },
    True: {
        "list": "tournament:field_list_all",
        "create": "tournament:field_create_all",
        "detail": "tournament:field_detail_all",
        "edit": "tournament:field_edit_all",
        "delete": "tournament:field_delete_all",
    },
}
