from .roles import ROLE_NAMES


def clean_user(u):
    return {
        **{
            k: u[k]
            for k in (
                "id",
                "username",
                "name",
                "role",
                "owners",
                "warehouses",
                "active",
            )
        },
        "role_name": ROLE_NAMES.get(u["role"], "Неизвестная роль"),
    }
