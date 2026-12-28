"""Stable layouts shared with the CET public renderer and admin editor."""

from app.modules.setting.chrome_schemas import ChromeLayout, ChromeSlot


def default_layout(slot: ChromeSlot) -> ChromeLayout:
    if slot == "header":
        rows = [
            {
                "id": "h-topbar",
                "kind": "topbar",
                "zones": [
                    {
                        "id": "h-topbar-start",
                        "blocks": [
                            {
                                "id": "h-contact",
                                "type": "contact",
                                "contact_items": ["phone", "email"],
                            },
                        ],
                    },
                    {
                        "id": "h-topbar-end",
                        "blocks": [
                            {
                                "id": "h-university",
                                "type": "link",
                                "title_vi": "Trường Đại học Vinh",
                                "title_en": "Vinh University",
                                "href": "https://vinhuni.edu.vn/",
                                "open_in_new_tab": True,
                                "icon": "university",
                            },
                            {
                                "id": "h-webmail",
                                "type": "link",
                                "title_vi": "Thư điện tử",
                                "title_en": "Webmail",
                                "href": "https://outlook.office.com/",
                                "open_in_new_tab": True,
                                "hidden_mobile": True,
                            },
                            {"id": "h-language", "type": "language_switcher"},
                        ],
                    },
                ],
            },
            {
                "id": "h-brandbar",
                "kind": "brandbar",
                "zones": [
                    {
                        "id": "h-brandbar-start",
                        "blocks": [
                            {"id": "h-brand", "type": "brand"},
                        ],
                    },
                    {
                        "id": "h-brandbar-end",
                        "blocks": [
                            {"id": "h-search", "type": "search"},
                        ],
                    },
                ],
            },
            {
                "id": "h-navbar",
                "kind": "navbar",
                "zones": [
                    {
                        "id": "h-navbar-main",
                        "blocks": [
                            {"id": "h-navigation", "type": "navigation"},
                        ],
                    },
                ],
            },
        ]
    else:
        rows = [
            {
                "id": "f-main",
                "kind": "columns",
                "zones": [
                    {
                        "id": "f-col-contact",
                        "blocks": [
                            {
                                "id": "f-contact",
                                "type": "contact",
                                "contact_items": [
                                    "address",
                                    "phone",
                                    "email",
                                    "website",
                                    "facebook",
                                ],
                            },
                        ],
                    },
                    {
                        "id": "f-col-org",
                        "blocks": [
                            {
                                "id": "f-faculties",
                                "type": "links",
                                "source": "faculties",
                            },
                        ],
                    },
                    {
                        "id": "f-col-links",
                        "blocks": [
                            {
                                "id": "f-useful",
                                "type": "links",
                                "source": "useful_links",
                            },
                        ],
                    },
                ],
            },
            {
                "id": "f-bottom",
                "kind": "bottom",
                "zones": [
                    {
                        "id": "f-bottom-zone",
                        "blocks": [
                            {"id": "f-copyright", "type": "copyright"},
                        ],
                    },
                ],
            },
        ]
    return ChromeLayout.model_validate({"version": 1, "slot": slot, "rows": rows})
