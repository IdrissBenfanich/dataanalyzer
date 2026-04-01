# DataAnalyzer – Guide du développeur

## Structure du projet

```
dataanalyzer/
│
├── app.py                  ← Point d'entrée (create_app factory)
├── config.py               ← Configuration centralisée
├── extensions.py           ← Helpers partagés (auth, DataFrame, Plotly)
├── requirements.txt
│
├── routes/                 ← Un Blueprint = un domaine fonctionnel
│   ├── __init__.py
│   ├── auth.py             ← /login, /logout, /
│   ├── admin.py            ← /admin/*  (admin only)
│   ├── home.py             ← /home, /upload, /clean, /filter, /export_csv
│   ├── merge.py            ← /merge, /merge/combine
│   ├── visualization.py    ← /visualization, /api/chart
│   ├── prediction.py       ← /prediction, /api/predict, /api/single_predict
│   └── dashboard.py        ← /dashboard, /api/dashboard/*
│
├── templates/
│   ├── base.html           ← Layout commun + barre latérale role-aware
│   ├── login.html          ← Page de connexion en 2 phases
│   ├── admin.html          ← Panel d'administration des utilisateurs
│   ├── 403.html            ← Page d'erreur accès refusé
│   ├── home.html
│   ├── merge.html
│   ├── visualization.html
│   ├── prediction.html
│   └── dashboard.html
│
├── uploads/                ← Fichiers uploadés (temporaire)
└── datastore/              ← DataFrames CSV par session
```

---

## Système de rôles

### 3 rôles disponibles

| Rôle       | Importer données | Nettoyer / Filtrer | Fusion | Visualisations | Admin panel |
|------------|:-:|:-:|:-:|:-:|:-:|
| **Admin**    | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Analyste** | ✅ | ✅ | ✅ | ✅ | ❌ |
| **Lecteur**  | ❌ | ❌ | ❌ | ✅ (read) | ❌ |

### Décorateurs disponibles (extensions.py)

```python
@login_required    # Tout utilisateur authentifié
@analyst_required  # Analyste ou Admin
@admin_required    # Admin uniquement
```

### Page de connexion en 2 phases

1. **Phase 1** — L'utilisateur choisit son espace (Administrateur ou Utilisateur)
2. **Phase 2** — Formulaire de connexion (+ inscription pour les utilisateurs)

L'espace Administrateur cache l'onglet "Créer un compte" et affiche
un bouton rouge pour différencier visuellement.

---

## Démarrage rapide

```bash
pip install -r requirements.txt
python app.py
```

Compte administrateur par défaut : `admin` / `admin123`
(modifiable via variables d'environnement `ADMIN_USER` et `ADMIN_PASS`)

---

## Ajouter une nouvelle fonctionnalité

1. Créer `routes/ma_feature.py` avec un Blueprint
2. L'importer et l'enregistrer dans `app.py → create_app()`
3. Créer `templates/ma_feature.html` qui étend `base.html`
4. Ajouter le lien dans `templates/base.html` (sidebar)
