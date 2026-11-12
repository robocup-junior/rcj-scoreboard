"""Route names of the two Fields pages: one league's, and the tournament-level one."""

FIELD_ROUTES = {
    False: {
        "list": "tournament:field_list",
        "create": "tournament:field_create",
        "detail": "tournament:field_detail",
        "edit": "tournament:field_edit",
        "delete": "tournament:field_delete",
        "window_create": "tournament:availability_create",
        "window_edit": "tournament:availability_edit",
        "window_delete": "tournament:availability_delete",
    },
    True: {
        "list": "tournament:field_list_all",
        "create": "tournament:field_create_all",
        "detail": "tournament:field_detail_all",
        "edit": "tournament:field_edit_all",
        "delete": "tournament:field_delete_all",
        "window_create": "tournament:field_availability_create_all",
        "window_edit": "tournament:field_availability_edit_all",
        "window_delete": "tournament:field_availability_delete_all",
    },
}
