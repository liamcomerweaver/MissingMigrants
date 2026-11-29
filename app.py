"""
The World's Missing Migrants: Dash dashboard of IOM Missing Migrants Project data.

Generated from Missing_Migrants_Dashboard.ipynb, so the two stay in step.

Run locally:   python app.py              (then open http://127.0.0.1:8050)
Deploy:        gunicorn app:server        (e.g. on Render, Railway, Heroku or a VM)

Files that must sit next to this script:
    MM_Cleaned_112926.csv     the cleaned data
    assets/ticker.css         styles for the moving incident ticker
    requirements.txt          Python packages
"""

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent

# The CSV is found next to this script. Set MM_DATA_PATH to use a file somewhere else.
DATA_PATH = Path(os.environ.get("MM_DATA_PATH", HERE / "MM_Cleaned_112926.csv"))

# Basemap for the map. No access token needed: "carto-voyager", "carto-positron",
# "carto-darkmatter", "open-street-map", or "white-bg" for a blank background.
MAP_STYLE = "carto-voyager"

DEFAULT_MAP_VIEW = "points"     # "points" (incidents) or "heatmap"
ONE_DOT_PER_PERSON = True       # Incidents view: one dot per person (True) or one sized dot per incident (False)
STORIES_COUNT = 40              # how many recent incidents the ticker and stories list show
TICKER_SPEED = 60               # ticker speed in pixels per second: lower = slower
SHOW_STORIES_LIST = False       # start with the full stories list open beside the map

ASSETS_DIR = HERE / "assets"


import logging
from pathlib import Path
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from statsmodels.tsa.seasonal import seasonal_decompose   # was missing in app.py

from dash import Dash, dcc, html, Input, Output, State, ctx, no_update, ALL
from dash.exceptions import PreventUpdate
import dash_bootstrap_components as dbc

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("missing_migrants")

COD_DISPLAY_NAMES = {
    'COD_Accidental death': 'Other Accidents',
    'COD_Drowning': 'Drowning',
    'COD_Lack of Shelter, Food, or Water': 'Lack of Shelter, Food, or Water',
    'COD_Mixed or unknown': 'Mixed or unknown',
    'COD_Sickness / lack of access to adequate healthcare': 'Sickness',
    'COD_Vehicle accident / death linked to hazardous transport': 'Transportation Accident',
    'COD_Violence': 'Violence',
}
COD_COLUMNS = list(COD_DISPLAY_NAMES)

CHART_LAYOUT = {"plot_bgcolor": "rgba(0, 0, 0, 0)", "paper_bgcolor": "rgba(0, 0, 0, 0)"}
COLOR_SCHEME = px.colors.sequential.RdBu
HIGHLIGHT_COLOR = '#CC7A29'

ROUTE_COLORS = [
    '#2E5A87', '#8B4513', '#2F6B4F', '#8B3A62', '#CC7A29', '#5B4B8A', '#1A7F7F',
    '#994D4D', '#6B8E23', '#4A6670', '#9E6B4A', '#3D6B99', '#7A5D47', '#5C8A6B',
    '#87455A', '#B8860B', '#4F7178', '#8B6B4F', '#6A5D7B', '#5F8575',
]



def resolve_map_style(style):
    """Fall back to a blank background if the online basemap can't be reached.
    Without this, a map style that fails to load leaves the map unable to update."""
    if not style.startswith('carto'):
        return style
    import ssl
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen('https://basemaps.cartocdn.com/gl/voyager-gl-style/style.json', timeout=4)
        return style
    except (ssl.SSLError, urllib.error.HTTPError):
        return style          # reachable (only Python's certificates or the reply were the problem): keep tiles
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            return style
        logger.warning("Map tiles unreachable (offline?). Using a blank map background instead.")
        return 'white-bg'
    except Exception:
        logger.warning("Map tiles unreachable (offline?). Using a blank map background instead.")
        return 'white-bg'


MAP_STYLE = resolve_map_style(MAP_STYLE)
MAP_CENTER = dict(lat=22, lon=10)
MAP_ZOOM = 1.3


# Use a local copy of the page style if assets/spacelab.min.css exists, otherwise load it from the CDN.
LOCAL_CSS = (ASSETS_DIR / "spacelab.min.css").exists()


def load_data(filepath) -> pd.DataFrame:
    filepath = Path(filepath)
    if not filepath.exists():
        raise FileNotFoundError(
            f"Could not find {filepath.resolve()}. Put the CSV next to this notebook "
            "or change DATA_PATH in the Settings cell."
        )
    logger.info(f"Loading data from {filepath}")
    df = pd.read_csv(filepath, parse_dates=['Reported_Date'])

    for col in ['Region', 'Country', 'Migration Route']:
        if col in df.columns:
            df[col] = df[col].astype('category')

    numeric_cols = ['Total_Dead_and_Missing', 'Number_Dead', 'Minimum_Missing',
                    'Females', 'Males', 'Children', 'Unknown_Sex', 'Unknown_Age_Status',
                    'Confirmed_Adults']
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0)

    df['Month'] = df['Reported_Date'].dt.strftime('%Y-%m')
    logger.info(f"Loaded {len(df):,} records ({df.memory_usage(deep=True).sum() / 1e6:.1f} MB)")
    return df


class DataCache:
    def __init__(self, df: pd.DataFrame):
        self.df = df
        self._precompute_seasonality()

    def _precompute_seasonality(self):
        try:
            df_dated = self.df.dropna(subset=['Reported_Date']).set_index('Reported_Date')
            monthly = df_dated.resample('ME')['Total_Dead_and_Missing'].sum()
            if len(monthly) >= 24:
                monthly.index.freq = 'ME'
                self.seasonality = seasonal_decompose(monthly, model='additive', period=12).seasonal
            else:
                self.seasonality = None
        except Exception as e:
            logger.warning(f"Could not compute seasonality: {e}")
            self.seasonality = None

    def get_filtered_indices(self, year, region, country, cod, route, month=None) -> pd.Index:
        mask = pd.Series(True, index=self.df.index)
        if month:
            mask &= (self.df["Month"] == month)
        if year != "All":
            mask &= (self.df["Reported_Year"] == year)
        if region != "All":
            mask &= (self.df["Region"] == region)
        if country != "All":
            mask &= (self.df["Country"] == country)
        if route != "All":
            mask &= (self.df["Migration Route"] == route)
        if cod != "All" and cod in self.df.columns:
            mask &= (self.df[cod] == 1)
        return self.df.index[mask]


def build_dropdown_options(series, sort=True, add_all=True):
    unique_vals = series.dropna().unique().tolist()
    if sort:
        unique_vals = sorted(unique_vals)
    options = [{'label': str(x), 'value': x} for x in unique_vals]
    if add_all:
        options.insert(0, {'label': 'All', 'value': 'All'})
    return options


def empty_figure(fig_type='bar'):
    creators = {'bar': px.bar, 'pie': px.pie, 'treemap': px.treemap, 'line': px.line}
    return creators.get(fig_type, px.bar)().update_layout(**CHART_LAYOUT)


MM = load_data(DATA_PATH)
cache = DataCache(MM)
print("Seasonality computed:", cache.seasonality is not None)

options_year = build_dropdown_options(MM["Reported_Year"], sort=False)
options_region = build_dropdown_options(MM["Region"])
options_country = build_dropdown_options(MM["Country"])
options_route = build_dropdown_options(MM["Migration Route"])
options_cod = [{'label': 'All', 'value': 'All'}] + [
    {'label': COD_DISPLAY_NAMES[c], 'value': c} for c in COD_COLUMNS if c in MM.columns
]


CAUSE_VERBS = {   # (plural, singular)
    'COD_Drowning': ('drowned', 'drowned'),
    'COD_Violence': ('were killed by violence', 'was killed by violence'),
    'COD_Vehicle accident / death linked to hazardous transport': ('died in a vehicle or transport accident',) * 2,
    'COD_Sickness / lack of access to adequate healthcare': ('died of sickness or lack of healthcare',) * 2,
    'COD_Lack of Shelter, Food, or Water': ('died from lack of shelter, food or water',) * 2,
    'COD_Accidental death': ('died in an accident',) * 2,
    'COD_Mixed or unknown': ('died',) * 2,
}


def fix_text(s):
    """Repair accented text that was saved with the wrong encoding (e.g. 'BÃ©thune' -> 'Béthune')."""
    if not isinstance(s, str):
        return ''
    if 'Ã' in s or 'Å' in s or 'Ä' in s:
        for enc in ('cp1252', 'latin1'):
            try:
                return s.encode(enc).decode('utf8')
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
    return s


def _plural(n, one, many):
    return f"{n:,} {one if n == 1 else many}"


def _origin_phrase(origin):
    origin = fix_text(origin).strip()
    if not origin or origin.lower() in ('unknown', 'mixed'):
        return ''
    if origin.lower().startswith('multiple'):
        return ' from several countries'
    parts = [o.strip() for o in origin.split(',') if o.strip()]
    if len(parts) > 2:
        return ' from several countries'
    return ' from ' + ' and '.join(parts)


def incident_story(row):
    """One plain sentence, e.g. '12 people from Syria, including 3 children, drowned.'"""
    dead, missing = int(row['Number_Dead']), int(row['Minimum_Missing'])
    total = dead + missing
    children = int(row.get('Children', 0) or 0)
    if children >= total > 0:
        who = _plural(total, 'child', 'children') + _origin_phrase(row.get('Country of Origin'))
        children = 0
    else:
        who = _plural(total, 'person', 'people') + _origin_phrase(row.get('Country of Origin'))
    if children:
        who += f", including {_plural(children, 'child', 'children')},"
    causes = [c for c in COD_COLUMNS if bool(row.get(c, False))]
    if missing == 0:
        verb = CAUSE_VERBS.get(causes[0], ('died', 'died'))[total == 1] if causes else 'died'
    elif dead == 0:
        verb = 'went missing'
    else:
        verb = f"died or went missing ({dead:,} dead, {missing:,} missing)"
    return f"{who} {verb}."


def add_story_columns(df):
    df['Place'] = df['Location Description'].map(fix_text)
    df['Origin'] = df['Country of Origin'].map(fix_text)
    url = df['URL1'].fillna('').astype(str).str.split(',').str[0].str.strip()
    url = url.where(url.str.startswith('http'), '')
    df['Source_Link'] = url
    shared = url.map(url.value_counts()) >= 20          # same link on 20+ incidents = organisation page
    df['Source_Is_Article'] = (url != '') & ~shared
    df['Story'] = df.apply(incident_story, axis=1)
    df['Date_Label'] = df['Reported_Date'].map(lambda d: f"{d.day} {d:%b %Y}" if pd.notna(d) else 'Date unknown')
    df['Causes'] = df[COD_COLUMNS].apply(
        lambda r: ', '.join(COD_DISPLAY_NAMES[c] for c in COD_COLUMNS if r[c]), axis=1)
    return df


MM = add_story_columns(MM)
MM_BY_ID = MM.set_index('Incident_ID')
print(f"{MM['Source_Is_Article'].mean():.0%} of incidents link to a specific article or report; "
      f"{(MM['Source_Link'] == '').mean():.0%} have no link.")


HOVER_TEMPLATE = (
    "<b>%{customdata[1]}</b><br>"
    "%{customdata[2]}<br>"
    "Dead: %{customdata[3]:,.0f} · Missing: %{customdata[4]:,.0f}<br>"
    "Year: %{customdata[5]}<extra></extra>"
)
CUSTOM_COLS = ['Incident_ID', 'Migration Route', 'Country', 'Number_Dead', 'Minimum_Missing', 'Reported_Year']


def _map_points(df):
    df = df.dropna(subset=['Latitude', 'Longitude'])
    df = df[(df['Latitude'] != 0) & (df['Longitude'] != 0)].copy()
    df['Migration Route'] = df['Migration Route'].astype(str).replace('nan', 'Unknown route')
    df['Country'] = df['Country'].astype(str).replace('nan', '')
    return df


def explode_per_person(df, seed=0):
    """Repeat each incident once per person and spread the dots slightly so they are visible."""
    n = df['Total_Dead_and_Missing'].clip(lower=1).astype(int)
    out = df.loc[df.index.repeat(n)].copy()
    rng = np.random.default_rng(seed)
    spread = 0.02 * np.sqrt(n.loc[out.index].to_numpy())     # bigger incidents spread a bit wider
    angle = rng.uniform(0, 2 * np.pi, len(out))
    radius = spread * np.sqrt(rng.uniform(0, 1, len(out)))
    radius[n.loc[out.index].to_numpy() == 1] = 0
    out['Latitude'] = out['Latitude'] + radius * np.sin(angle)
    out['Longitude'] = out['Longitude'] + radius * np.cos(angle)
    return out


def _empty_map(message="No incidents match these filters"):
    fig = go.Figure(go.Scattermap())
    fig.update_layout(map=dict(style=MAP_STYLE, center=MAP_CENTER, zoom=MAP_ZOOM),
                      margin=dict(l=0, r=0, t=0, b=0), **CHART_LAYOUT,
                      annotations=[dict(text=message, showarrow=False, x=0.5, y=0.5,
                                        xref='paper', yref='paper', font=dict(size=16))])
    return fig


def _tiled_layout(fig, view):
    fig.update_layout(
        map=dict(style=MAP_STYLE, center=MAP_CENTER, zoom=MAP_ZOOM),
        margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False,
        uirevision=view,          # keeps zoom/pan when filters change
        **CHART_LAYOUT,
    )
    return fig


def map_points(df, per_person=False):
    if per_person:
        df = explode_per_person(df)
        df['marker_size'] = 5
    else:
        df = df.copy()
        df['marker_size'] = np.log1p(df['Total_Dead_and_Missing'])
        df['marker_size'] = 6 + (df['marker_size'] / max(df['marker_size'].max(), 1)) * 14
    routes = sorted(df['Migration Route'].unique())
    fig = go.Figure()
    for i, route in enumerate(routes):
        d = df[df['Migration Route'] == route]
        fig.add_trace(go.Scattermap(
            lat=d['Latitude'], lon=d['Longitude'], mode='markers', name=route,
            marker=dict(size=d['marker_size'], color=ROUTE_COLORS[i % len(ROUTE_COLORS)], opacity=0.65),
            customdata=d[CUSTOM_COLS].to_numpy(), hovertemplate=HOVER_TEMPLATE,
        ))
    return _tiled_layout(fig, 'points')


def map_heatmap(df, per_person=False):
    df = df.copy()
    df['weight'] = np.log1p(df['Total_Dead_and_Missing'])   # log so one huge shipwreck doesn't drown out everything
    fig = px.density_map(
        df, lat='Latitude', lon='Longitude', z='weight', radius=10,
        color_continuous_scale='YlOrRd', custom_data=CUSTOM_COLS,
    )
    fig.update_traces(hovertemplate=HOVER_TEMPLATE)
    fig.update_layout(coloraxis_showscale=False)
    return _tiled_layout(fig, 'heatmap')


MAP_BUILDERS = {'points': map_points, 'heatmap': map_heatmap}


def build_map(df, view='points', per_person=False):
    df = _map_points(df)
    if df.empty:
        return _empty_map()
    return MAP_BUILDERS.get(view, map_points)(df, per_person=per_person)


CALENDAR_TOP_ROUTES = 12          # routes shown in the "Routes over time" layout
CALENDAR_CUSHION = 3              # added to both sides of the ratio to calm tiny counts
ALL_MONTHS = pd.period_range(MM['Reported_Date'].min(), MM['Reported_Date'].max(), freq='M').strftime('%Y-%m')
MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
RATIO_TICKS = {0: 'normal<br>or calmer', 1: '2×', 2: '4×', 3: '8×+'}


def _month_label(m):
    y, mo = m.split('-')
    return f"{MONTH_NAMES[int(mo) - 1]} {y}"


def monthly_matrix(df, by_route=True):
    """Rows = routes (plus 'All routes'), columns = every month in the data."""
    total = df.groupby('Month')['Total_Dead_and_Missing'].sum().reindex(ALL_MONTHS, fill_value=0)
    rows = {'All routes': total}
    if by_route:
        per = (df.groupby(['Migration Route', 'Month'], observed=True)['Total_Dead_and_Missing'].sum()
                 .unstack(fill_value=0).reindex(columns=ALL_MONTHS, fill_value=0))
        top = per.sum(axis=1).sort_values(ascending=False).head(CALENDAR_TOP_ROUTES).index
        rows.update({str(r): per.loc[r] for r in top})
    return pd.DataFrame(rows).T


def normal_level(mat):
    """Centred 13-month rolling median for each row."""
    return mat.T.rolling(13, center=True, min_periods=6).median().T


def danger_score(mat):
    base = normal_level(mat)
    ratio = (mat + CALENDAR_CUSHION) / (base + CALENDAR_CUSHION)
    return np.log2(ratio), base, ratio


def build_danger_calendar(df, layout='routes', measure='danger', year='All', selected=None):
    """layout: 'routes' (route x month) or 'calendar' (year x month-of-year, for the filtered data).
    measure: 'danger' (times normal) or 'raw' (dead and missing)."""
    by_route = layout == 'routes'
    mat = monthly_matrix(df, by_route=by_route)
    if mat.values.sum() == 0:
        return empty_figure('bar').update_layout(
            annotations=[dict(text="No incidents match these filters", showarrow=False, x=0.5, y=0.5,
                              xref='paper', yref='paper')])
    score, base, ratio = danger_score(mat)

    months = list(mat.columns)
    if year != 'All':
        months = [m for m in months if m.startswith(str(year))]

    def hover(row, m):
        v, b, r = mat.at[row, m], base.at[row, m], ratio.at[row, m]
        txt = f"<b>{row}</b><br>{_month_label(m)}<br>{v:,.0f} dead and missing"
        if pd.notna(b):
            txt += f"<br>Normal month here ≈ {b:,.0f}<br>{r:.1f}× normal"
        return txt + "<br><i>Click to see these incidents</i>"

    if by_route:
        rows = list(mat.index)
        z_src = score if measure == 'danger' else mat
        z = z_src.loc[rows, months].to_numpy(dtype=float)
        x = [pd.Period(m, 'M').to_timestamp() for m in months]
        y = rows
        text = [[hover(r, m) for m in months] for r in rows]
        custom = [[[r, m] for m in months] for r in rows]
    else:
        row = mat.index[0]
        years = sorted({m[:4] for m in months}, reverse=True)
        y = years
        x = MONTH_NAMES
        grid = lambda f: [[f(f"{yy}-{mm:02d}") for mm in range(1, 13)] for yy in years]
        src = score if measure == 'danger' else mat
        z = np.array(grid(lambda m: src.at[row, m] if m in src.columns else np.nan), dtype=float)
        text = grid(lambda m: hover(row, m) if m in mat.columns else '')
        custom = grid(lambda m: [None, m])

    if measure == 'danger':
        z = np.where(np.isnan(z), np.nan, np.clip(z, 0, None))   # calmer-than-normal months stay white
        colour = dict(colorscale=[[0, '#ffffff'], [0.15, '#fde4c8'], [0.45, '#f4a261'], [0.75, '#c9553d'], [1, '#6b1d12']],
                      zmin=0, zmax=3,
                      colorbar=dict(title='vs normal', tickvals=list(RATIO_TICKS), ticktext=list(RATIO_TICKS.values())))
    else:
        zmax = float(np.nanpercentile(z[z > 0], 97)) if np.any(z > 0) else 1
        colour = dict(colorscale='YlOrRd', zmin=0, zmax=max(zmax, 1), colorbar=dict(title='dead and<br>missing'))

    fig = go.Figure(go.Heatmap(z=z, x=x, y=y, text=text, customdata=custom, hoverinfo='text',
                               hovertemplate='%{text}<extra></extra>', xgap=1, ygap=1, **colour))
    fig.update_layout(**CHART_LAYOUT, margin=dict(l=10, r=10, t=10, b=10),
                      yaxis=dict(autorange='reversed', automargin=True), xaxis=dict(automargin=True))
    if by_route:
        fig.update_xaxes(dtick='M12', tickformat='%Y')

    # outline the month the map is currently showing
    if selected and selected.get('month'):
        m = selected['month']
        if by_route and (selected.get('route') or 'All routes') in y and m in months:
            ts = pd.Period(m, 'M').to_timestamp()
            r_i = y.index(selected.get('route') or 'All routes')
            fig.add_shape(type='rect', x0=ts - pd.Timedelta(days=15), x1=ts + pd.Timedelta(days=15),
                          y0=r_i - 0.5, y1=r_i + 0.5, line=dict(color='black', width=2))
        elif not by_route and m[:4] in y:
            c_i, r_i = int(m[5:]) - 1, y.index(m[:4])
            fig.add_shape(type='rect', x0=c_i - 0.5, x1=c_i + 0.5, y0=r_i - 0.5, y1=r_i + 0.5,
                          line=dict(color='black', width=2))
    return fig


def most_dangerous_months(df, n=10):
    """The months furthest above normal (handy outside the app too)."""
    mat = monthly_matrix(df)
    score, base, ratio = danger_score(mat)
    out = (pd.DataFrame({'dead_and_missing': mat.stack(), 'normal_month': base.stack(), 'times_normal': ratio.stack()})
             .dropna().query('dead_and_missing >= 10').sort_values('times_normal', ascending=False)
             .groupby(level=0).head(2).head(n))          # at most two months per route, so one route can't fill the list
    return out.round(1)


# The ticker's animation lives in a small local stylesheet (no internet needed). Dash loads every .css in assets/.
TICKER_CSS = '''
.mm-ticker { position: sticky; top: 0; z-index: 1100; display: flex; align-items: stretch;
             background: #1f1f1f; color: #f5f1ea; border-radius: 6px; overflow: hidden;
             font-size: 0.9rem; margin-bottom: 0.75rem; box-shadow: 0 2px 8px rgba(0,0,0,0.2); }
.mm-ticker-label { flex: none; background: #CC7A29; color: #fff; font-weight: 700; letter-spacing: 0.08em;
                   font-size: 0.75rem; padding: 0.6rem 0.9rem; display: flex; align-items: center; }
.mm-ticker-window { flex: 1; overflow: hidden; white-space: nowrap; }
.mm-ticker-track { display: inline-block; padding-left: 100%; animation: mm-ticker-scroll linear infinite; }
.mm-ticker-window:hover .mm-ticker-track,
.mm-ticker-window:focus-within .mm-ticker-track { animation-play-state: paused; }
@keyframes mm-ticker-scroll { from { transform: translateX(0); } to { transform: translateX(-100%); } }
.mm-ticker-item { display: inline-flex; align-items: center; gap: 0.5rem; padding: 0.6rem 0; }
.mm-ticker-item::after { content: "●"; color: #CC7A29; font-size: 0.5rem; margin: 0 1.75rem; }
.mm-ticker-date { color: #e0a463; font-weight: 700; font-size: 0.75rem; text-transform: uppercase; }
.mm-ticker-story { background: none; border: none; color: inherit; padding: 0; cursor: pointer; font: inherit; }
.mm-ticker-story:hover { text-decoration: underline; }
.mm-ticker-place { color: #b9b2a8; font-size: 0.8rem; }
.mm-ticker-item a { color: #f2c48d; font-weight: 600; font-size: 0.8rem; }
.mm-ticker-toggle { flex: none; background: #2d2d2d; color: #f5f1ea; border: none; border-left: 1px solid #444;
                    font-size: 0.75rem; padding: 0 0.9rem; cursor: pointer; }
.mm-ticker-toggle:hover { background: #3a3a3a; }
.mm-story-open { background: none; border: none; padding: 0; text-align: left; color: inherit; cursor: pointer; }
.mm-story-open:hover { text-decoration: underline; }
@media (prefers-reduced-motion: reduce) {
  .mm-ticker-track { animation: none; padding-left: 0.9rem; }
  .mm-ticker-window { overflow-x: auto; }
}
'''
ticker_css_path = ASSETS_DIR / "ticker.css"
try:   # keep assets/ticker.css in step with the code above (skipped quietly on a read-only server)
    if not ticker_css_path.exists() or ticker_css_path.read_text(encoding="utf-8") != TICKER_CSS:
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        ticker_css_path.write_text(TICKER_CSS, encoding="utf-8")
except OSError as e:
    logger.warning(f"Could not write {ticker_css_path}: {e}")

app = Dash(
    __name__,
    assets_folder=str(ASSETS_DIR),
    # Uses the saved copy of the style in assets/ if present, otherwise loads it online.
    external_stylesheets=[] if LOCAL_CSS else [dbc.themes.SPACELAB],
    meta_tags=[{'name': 'viewport', 'content': 'width=device-width, initial-scale=1.0'}],
    suppress_callback_exceptions=True,
)

MAP_CONFIG = {'responsive': True, 'displayModeBar': True, 'displaylogo': False, 'scrollZoom': True}

LABEL_STYLE = {'fontSize': '0.75rem', 'fontWeight': '500', 'color': '#444'}
PANEL_STYLE = {
    'position': 'absolute', 'backgroundColor': 'rgba(255, 255, 255, 0.95)',
    'borderRadius': '8px', 'boxShadow': '0 2px 10px rgba(0,0,0,0.15)', 'zIndex': '1000',
}


def make_section_header(title, subtitle=None):
    components = [html.H3(title, className="text-center mb-2")]
    if subtitle:
        components.append(html.P(subtitle, className="text-center text-muted small"))
    return html.Div(components, className="mb-3")


def make_chart_card(graph_id, title, subtitle=None, full_width=False):
    return dbc.Col([
        make_section_header(title, subtitle),
        dcc.Loading(type="circle", children=[
            dcc.Graph(id=graph_id, figure={}, config={'responsive': True}, style={'height': '450px'})
        ])
    ], xs=12, lg=12 if full_width else 6, className="mb-4")


def make_map_graph(view, figure):
    """The map graph, wrapped in a Div whose `key` is the map view.

    When the view changes, the new key makes the browser build a fresh map instead of
    morphing the old one. Morphing one map type into another can hit Plotly bugs that
    freeze the map.
    Within the same view the key stays the same, so filter changes update the map in
    place and your zoom is kept.
    """
    return html.Div(key=f"map-{view}", children=dcc.Graph(
        id="map-incidents", figure=figure, config=MAP_CONFIG,
        style={'height': '75vh', 'width': '100%'},
    ))


def make_filter(label, component_id, options):
    return html.Div([
        html.Label(label, style=LABEL_STYLE),
        dcc.Dropdown(id=component_id, value="All", options=options, clearable=False,
                     style={'fontSize': '0.8rem'}),
    ], style={'marginBottom': '0.5rem'})


app.layout = dbc.Container([
    dcc.Store(id='store-filter-indices', data=[]),
    dcc.Store(id='selected-month', data=None),   # {'route': ..., 'month': 'YYYY-MM'} set by the danger calendar

    html.Div(className="py-3"),
    dbc.Row([dbc.Col([
        html.H1("The World's Missing Migrants", className="text-center fw-bold", style={'color': HIGHLIGHT_COLOR}),
        html.P([
            "Data Source: International Organization for Migration's Missing Migrants Project: ",
            html.A("missingmigrants.iom.int", href="https://missingmigrants.iom.int/", target="_blank"),
        ], className="text-center text-muted"),
    ], width=12)]),

    # Moving incident ticker (pauses on hover). The track's contents come from update_stories().
    html.Div([
        html.Div("LATEST", className="mm-ticker-label"),
        html.Div(id='ticker-window', className="mm-ticker-window"),
        html.Button("☰ All stories", id='btn-toggle-stories', className="mm-ticker-toggle", n_clicks=0,
                    title="Show or hide the full list of incident stories"),
    ], className="mm-ticker"),

    dbc.Row([dbc.Col([html.Div([
        dcc.Loading(type="circle", children=[
            html.Div(id="map-wrapper", children=make_map_graph(DEFAULT_MAP_VIEW, {}),
                     style={'height': '75vh'}),
        ]),

        # Floating filter panel (top-left)
        html.Div([html.Div([
            html.Div("MAP VIEW", style={'fontSize': '0.7rem', 'fontWeight': '600', 'letterSpacing': '0.1em',
                                        'color': '#666', 'marginBottom': '0.4rem'}),
            dbc.RadioItems(
                id='map-view', value=DEFAULT_MAP_VIEW,
                options=[
                    {'label': 'Incidents (one dot per person)' if ONE_DOT_PER_PERSON else 'Incidents',
                     'value': 'points'},
                    {'label': 'Heatmap', 'value': 'heatmap'},
                ],
                style={'fontSize': '0.8rem'}, className="mb-2",
            ),
            html.Div("FILTERS", style={'fontSize': '0.7rem', 'fontWeight': '600', 'letterSpacing': '0.1em',
                                       'color': '#666', 'margin': '0.5rem 0 0.75rem', 'borderTop': '1px solid #ddd',
                                       'borderBottom': '1px solid #ddd', 'padding': '0.5rem 0'}),
            make_filter("Year", "filter-year", options_year),
            make_filter("Region", "filter-region", options_region),
            make_filter("Route", "filter-route", options_route),
            make_filter("Cause of Death", "filter-cod", options_cod),
            make_filter("Country", "filter-country", options_country),
            html.Div(id='month-chip'),
        ], style={'padding': '1rem'})],
        style={**PANEL_STYLE, 'top': '10px', 'left': '10px', 'width': '220px',
               'maxHeight': '90%', 'overflowY': 'auto'}),

        # Summary stats (top-right)
        html.Div([html.Div(id="summary-stats")],
                 style={**PANEL_STYLE, 'top': '10px', 'right': '10px', 'padding': '1rem'}),

        # Incident card (bottom-right)
        html.Div([html.Div(id="incident-details")],
                 style={**PANEL_STYLE, 'bottom': '20px', 'right': '10px', 'width': '340px',
                        'maxHeight': '60%', 'overflowY': 'auto', 'padding': '1rem 1.25rem'}),
    ], style={'position': 'relative'})], id='map-col', xs=12, lg=9 if SHOW_STORIES_LIST else 12),

    # Full incident stories list (right of the map), opened with the "All stories" button
    dbc.Col([html.Div([
        html.Div("INCIDENT STORIES", style={'fontSize': '0.7rem', 'fontWeight': '600', 'letterSpacing': '0.1em',
                                            'color': '#666'}),
        html.Div(id='stories-caption', style={'fontSize': '0.75rem', 'color': '#888', 'margin': '0.25rem 0 0.5rem'}),
        dbc.Switch(id='stories-articles-only', label='Only incidents with a source article', value=False,
                   style={'fontSize': '0.8rem'}),
        html.Div(id='incident-stories', style={'overflowY': 'auto', 'flex': '1'}),
    ], style={'height': '75vh', 'display': 'flex', 'flexDirection': 'column', 'padding': '0.75rem 1rem',
              'backgroundColor': '#faf8f5', 'borderRadius': '8px', 'border': '1px solid #eee'})],
        id='stories-col', xs=12, lg=3, style={} if SHOW_STORIES_LIST else {'display': 'none'}),
    ], className="g-2", style={'marginBottom': '2rem'}),

    dbc.Row([
        make_chart_card("chart-by-year", "Dead and Missing Migrants by Year"),
        make_chart_card("chart-by-month", "Dead and Missing Migrants by Month"),
    ]),
    dbc.Row([
        make_chart_card("chart-by-cod", "Incident Count by Cause of Death",
                        "A single incident can present more than one cause of death."),
        make_chart_card("chart-by-region", "Dead and Missing Migrants by Region"),
    ]),
    dbc.Row([
        make_chart_card("chart-by-sex", "Dead and Missing Migrants by Sex"),
        make_chart_card("chart-by-age", "Dead and Missing Migrants by Age"),
    ]),

    dbc.Row([dbc.Col([
        make_section_header("When was it most dangerous?",
                            "Each cell is one month. Red means far more people died or went missing than in a normal "
                            "month on that route. Click a cell to see those incidents on the map and in the stories."),
        html.Div([
            dbc.RadioItems(id='calendar-measure', value='danger', inline=True,
                           options=[{'label': 'Danger vs normal', 'value': 'danger'},
                                    {'label': 'Dead and missing', 'value': 'raw'}]),
            html.Span("|", style={'color': '#ccc', 'margin': '0 1rem'}),
            dbc.RadioItems(id='calendar-layout', value='routes', inline=True,
                           options=[{'label': 'Routes over time', 'value': 'routes'},
                                    {'label': 'Year by month', 'value': 'calendar'}]),
        ], style={'display': 'flex', 'justifyContent': 'center', 'flexWrap': 'wrap', 'fontSize': '0.85rem'}),
        html.Div(id='calendar-note', className="text-center text-muted small mt-1"),
        dcc.Loading(type="circle", children=[
            dcc.Graph(id='danger-calendar', figure={}, config={'responsive': True, 'displayModeBar': False},
                      style={'height': '520px'})]),
        html.P("Counts are deaths, not death rates: a red month can mean more danger, more people crossing, or both. "
               "The latest months are often under-reported at first.",
               className="text-center text-muted small"),
    ], width=12, className="mb-4")]),

    dbc.Row([dbc.Col([
        dbc.Button("Download Selected Data", id="btn-download", color="info", size="lg"),
        dcc.Download(id="download-csv"),
    ], width=12, className="text-center mb-4")]),

    html.Div(className="py-4"),
], fluid=True)


@app.callback(Output('filter-country', 'options'), Input('filter-region', 'value'))
def update_country_options(region):
    if region == "All":
        countries = MM['Country'].dropna().unique()
    else:
        countries = MM.loc[MM['Region'] == region, 'Country'].dropna().unique()
    return [{'label': 'All', 'value': 'All'}] + [{'label': c, 'value': c} for c in sorted(countries)]


@app.callback(
    Output('store-filter-indices', 'data'),
    Input('filter-year', 'value'), Input('filter-region', 'value'), Input('filter-country', 'value'),
    Input('filter-cod', 'value'), Input('filter-route', 'value'), Input('selected-month', 'data'),
)
def filter_and_store_indices(year, region, country, cod, route, selected=None):
    month = (selected or {}).get('month')
    indices = cache.get_filtered_indices(year, region, country, cod, route, month)
    logger.info(f"Filtered to {len(indices):,} records")
    return indices.tolist()


@app.callback(
    Output('danger-calendar', 'figure'), Output('calendar-note', 'children'),
    Input('filter-year', 'value'), Input('filter-region', 'value'), Input('filter-country', 'value'),
    Input('filter-cod', 'value'), Input('filter-route', 'value'),
    Input('calendar-measure', 'value'), Input('calendar-layout', 'value'), Input('selected-month', 'data'),
)
def update_danger_calendar(year, region, country, cod, route, measure, layout, selected):
    # The normal level needs the full history, so the year filter only trims the columns shown.
    # "Routes over time" always shows the main routes side by side; "Year by month" follows the route filter.
    route_for_data = 'All' if layout == 'routes' else route
    idx = cache.get_filtered_indices('All', region, country, cod, route_for_data)
    fig = build_danger_calendar(MM.loc[idx], layout=layout, measure=measure, year=year, selected=selected)
    if layout == 'routes':
        note = f"Showing all routes plus the {CALENDAR_TOP_ROUTES} with the most dead and missing."
    else:
        note = "Showing " + ("all routes combined." if route == 'All' else f"{route}.")
    return fig, note


@app.callback(
    Output('selected-month', 'data'), Output('filter-route', 'value'),
    Input('danger-calendar', 'clickData'), Input('btn-clear-month', 'n_clicks'),
    State('calendar-layout', 'value'),
    prevent_initial_call=True,
)
def select_month(clickData, clear_clicks, layout='routes'):
    if ctx.triggered_id == 'btn-clear-month':
        return None, no_update
    if not clickData or not clickData.get('points'):
        raise PreventUpdate
    pt = clickData['points'][0]
    if pt.get('customdata'):
        route, month = pt['customdata']
    elif layout == 'routes':                # fall back to the cell's axis labels
        route, month = pt['y'], pd.Timestamp(pt['x']).strftime('%Y-%m')
    else:
        route, month = None, f"{pt['y']}-{MONTH_NAMES.index(pt['x']) + 1:02d}"
    if route is None:                       # "Year by month" layout: keep the current route filter
        return {'route': None, 'month': month}, no_update
    return {'route': route, 'month': month}, ('All' if route == 'All routes' else route)


@app.callback(Output('month-chip', 'children'), Input('selected-month', 'data'))
def show_month_chip(selected):
    hidden = dbc.Button(id='btn-clear-month', style={'display': 'none'})
    if not selected or not selected.get('month'):
        return hidden
    return html.Div([
        html.Div("MONTH", style={**LABEL_STYLE, 'marginTop': '0.5rem'}),
        html.Div([
            html.Span(_month_label(selected['month']), style={'fontWeight': '600', 'color': HIGHLIGHT_COLOR}),
            dbc.Button("✕ show all months", id='btn-clear-month', color='link', size='sm',
                       style={'fontSize': '0.75rem', 'padding': '0 0 0 0.5rem'}),
        ]),
    ])


@app.callback(Output('summary-stats', 'children'), Input('store-filter-indices', 'data'))
def update_summary(indices):
    if not indices:
        return html.Div("No data matches filters", style={'color': '#888', 'fontSize': '0.9rem'})
    df = MM.loc[indices]
    return html.Div([
        html.Div([
            html.Span(f"{len(df):,}", style={'fontSize': '1.5rem', 'fontWeight': '700', 'color': HIGHLIGHT_COLOR}),
            html.Span(" incidents", style={'fontSize': '0.85rem', 'color': '#666', 'marginLeft': '0.25rem'}),
        ]),
        html.Div([
            html.Span(f"{df['Total_Dead_and_Missing'].sum():,.0f}",
                      style={'fontSize': '1.5rem', 'fontWeight': '700', 'color': '#c9553d'}),
            html.Span(" dead/missing", style={'fontSize': '0.85rem', 'color': '#666', 'marginLeft': '0.25rem'}),
        ]),
    ])


@app.callback(
    Output('map-wrapper', 'children'),
    Input('store-filter-indices', 'data'), Input('map-view', 'value'),
)
def update_map(indices, view):
    fig = build_map(MM.loc[indices], view, per_person=ONE_DOT_PER_PERSON) if indices else _empty_map()
    return make_map_graph(view, fig)


SOURCE_BUTTON_STYLE = {
    'display': 'block', 'textAlign': 'center', 'padding': '0.6rem 1rem', 'marginTop': '0.75rem',
    'backgroundColor': HIGHLIGHT_COLOR, 'color': 'white', 'borderRadius': '6px',
    'textDecoration': 'none', 'fontSize': '0.95rem', 'fontWeight': '600',
}
MUTED = {'margin': '0', 'color': '#666', 'fontSize': '0.85rem'}


def source_link(row, compact=False):
    """'Read the source' link, or who reported it when there is no link."""
    link = row['Source_Link']
    reporter = fix_text(row.get('Info Source', '')) or 'an unnamed source'
    if not link:
        return html.Span(f"No link available. Reported by {reporter}.", style={'fontSize': '0.8rem', 'color': '#888'})
    label = "Read the source" if row['Source_Is_Article'] else "Visit the reporting organisation"
    if compact:
        return html.A(label + " ↗", href=link, target="_blank",
                      style={'fontSize': '0.8rem', 'color': HIGHLIGHT_COLOR, 'fontWeight': '600'})
    return html.A(label + " ↗", href=link, target="_blank", style=SOURCE_BUTTON_STYLE)


def incident_card(incident_id):
    row = MM_BY_ID.loc[incident_id]
    if isinstance(row, pd.DataFrame):
        row = row.iloc[0]
    facts = [("Dead", row['Number_Dead']), ("Missing", row['Minimum_Missing']),
             ("Survivors", row.get('Survivors', 0)), ("Children", row.get('Children', 0)),
             ("Women", row.get('Females', 0)), ("Men", row.get('Males', 0))]
    fact_items = [
        html.Div([html.Div(f"{int(v):,}", style={'fontSize': '1.2rem', 'fontWeight': '700', 'color': '#c9553d'}),
                  html.Div(k, style={'fontSize': '0.7rem', 'color': '#777'})],
                 style={'textAlign': 'center', 'minWidth': '60px'})
        for k, v in facts if (pd.notna(v) and v > 0) or k in ("Dead", "Missing")
    ]
    details = []
    if row['Origin'] and row['Origin'].lower() != 'unknown':
        details.append(html.Div([html.B("From: "), row['Origin']]))
    if row['Causes']:
        details.append(html.Div([html.B("Cause: "), row['Causes']]))
    details.append(html.Div([html.B("Route: "), str(row['Migration Route'])]))
    details.append(html.Div([html.B("Reported by: "), fix_text(row.get('Info Source', '')) or 'Unknown']))
    return html.Div([
        html.Div(row['Date_Label'], style={'fontSize': '0.75rem', 'fontWeight': '600', 'color': HIGHLIGHT_COLOR,
                                           'letterSpacing': '0.05em', 'textTransform': 'uppercase'}),
        html.Div(row['Place'], style={'fontSize': '0.95rem', 'fontWeight': '600', 'margin': '0.2rem 0 0.4rem'}),
        html.P(row['Story'], style={'fontSize': '0.9rem', 'margin': '0 0 0.5rem'}),
        html.Div(fact_items, style={'display': 'flex', 'flexWrap': 'wrap', 'gap': '0.5rem', 'margin': '0.5rem 0'}),
        html.Div(details, style={'fontSize': '0.8rem', 'color': '#444', 'lineHeight': '1.5'}),
        source_link(row),
    ])


@app.callback(
    Output('incident-details', 'children'),
    Input('map-incidents', 'clickData'), Input({'type': 'story-open', 'id': ALL, 'where': ALL}, 'n_clicks'),
)
def display_incident_details(clickData, story_clicks=None):
    hint = html.P("Click any dot or story to read about that incident and open its source.", style=MUTED)
    trig = ctx.triggered_id
    if isinstance(trig, dict) and trig.get('type') == 'story-open':
        # A story in the ticker or the list was clicked. Ignore the re-render of fresh (unclicked) buttons.
        if not any(t.get('value') for t in ctx.triggered):
            return no_update
        return incident_card(trig['id']) if trig['id'] in MM_BY_ID.index else hint
    if clickData is None:
        return hint
    try:
        points = clickData.get('points', [])
        customdata = points[0].get('customdata') if points else None
        if not customdata:
            # A cluster bubble, or a heatmap area: no single incident to show.
            return html.P("This bubble holds several incidents. Zoom in and click a single dot to read about it.",
                          style=MUTED)
        incident_id = customdata[0]
        if incident_id not in MM_BY_ID.index:
            return hint
        return incident_card(incident_id)
    except Exception as e:
        logger.error(f"Error in display_incident_details: {e}")
        return hint


def _short(text, n=70):
    return text if len(text) <= n else text[:n - 1].rsplit(' ', 1)[0] + '…'


def ticker_item(row):
    parts = [
        html.Span(row['Date_Label'], className="mm-ticker-date"),
        html.Button(row['Story'], id={'type': 'story-open', 'id': row['Incident_ID'], 'where': 'ticker'},
                    className="mm-ticker-story", title="Open the incident card"),
        html.Span(_short(row['Place']), className="mm-ticker-place"),
    ]
    if row['Source_Link']:
        parts.append(html.A("Read the source ↗" if row['Source_Is_Article'] else "Reporting organisation ↗",
                            href=row['Source_Link'], target="_blank"))
    return html.Span(parts, className="mm-ticker-item")


@app.callback(
    Output('incident-stories', 'children'), Output('stories-caption', 'children'),
    Output('ticker-window', 'children'),
    Input('store-filter-indices', 'data'), Input('stories-articles-only', 'value'),
)
def update_stories(indices, articles_only=False):
    if not indices:
        none = "No incidents match these filters."
        return [], none, html.Div(html.Span(none, className="mm-ticker-item"), id='ticker-track',
                                  className="mm-ticker-track", key='empty')
    df = MM.loc[indices]
    if articles_only:
        df = df[df['Source_Is_Article']]
    recent = df.sort_values('Reported_Date', ascending=False).head(STORIES_COUNT)
    items = [
        html.Div([
            html.Div(row['Date_Label'], style={'fontSize': '0.7rem', 'fontWeight': '600', 'color': HIGHLIGHT_COLOR}),
            html.Button(row['Story'], id={'type': 'story-open', 'id': row['Incident_ID'], 'where': 'list'},
                        className="mm-story-open", style={'fontSize': '0.85rem'}, title="Open the incident card"),
            html.Div(row['Place'], style={'fontSize': '0.75rem', 'color': '#777'}),
            source_link(row, compact=True),
        ], style={'padding': '0.6rem 0', 'borderBottom': '1px solid #e8e4de'})
        for _, row in recent.iterrows()
    ]
    kind = "incidents with a source article" if articles_only else "incidents"
    caption = f"The {len(recent):,} most recent of {len(df):,} {kind} matching your filters."
    ticker = [ticker_item(row) for _, row in recent.iterrows()]
    # Rough width of the text (about 7.5 px per character, plus one screen width of run-in) sets the duration,
    # so the ticker moves at about TICKER_SPEED pixels per second however many stories there are.
    chars = sum(len(r['Date_Label']) + len(r['Story']) + min(len(r['Place']), 70) + 22 for _, r in recent.iterrows())
    duration = (chars * 7.5 + 1400) / TICKER_SPEED
    # A new key each time the stories change makes the ticker restart from the newest story.
    key = str(hash(tuple(recent['Incident_ID'])))
    track = html.Div(ticker, id='ticker-track', className="mm-ticker-track", key=key,
                     style={'animationDuration': f"{duration:.0f}s"})
    return items, caption, track


@app.callback(
    Output('map-col', 'lg'), Output('stories-col', 'style'), Output('btn-toggle-stories', 'children'),
    Input('btn-toggle-stories', 'n_clicks'),
)
def toggle_stories(n_clicks):
    show = SHOW_STORIES_LIST != bool((n_clicks or 0) % 2)
    if show:
        return 9, {}, "✕ Hide list"
    return 12, {'display': 'none'}, "☰ All stories"


@app.callback(Output('chart-by-year', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_year(indices):
    if not indices:
        return empty_figure('bar')
    yearly = MM.loc[indices].groupby('Reported_Year')[['Number_Dead', 'Minimum_Missing']].sum().reset_index()
    fig = px.bar(yearly, x='Reported_Year', y=['Number_Dead', 'Minimum_Missing'],
                 color_discrete_sequence=COLOR_SCHEME,
                 labels={'value': 'Number of Migrants', 'Reported_Year': 'Year', 'variable': ''})
    fig.update_layout(**CHART_LAYOUT, xaxis_tickangle=-45,
                      legend=dict(yanchor="top", y=0.99, xanchor="right", x=0.99))
    return fig


@app.callback(Output('chart-by-month', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_month(indices):
    if not indices:
        return empty_figure('bar')
    df = MM.loc[indices].dropna(subset=['Reported_Date']).set_index('Reported_Date')
    monthly = df.resample('ME')[['Number_Dead', 'Minimum_Missing']].sum()
    fig = px.bar(monthly, y=['Number_Dead', 'Minimum_Missing'], color_discrete_sequence=COLOR_SCHEME,
                 labels={'value': 'Number of Migrants', 'Reported_Date': 'Date', 'variable': ''})
    fig.update_layout(**CHART_LAYOUT, xaxis_tickangle=-90,
                      legend=dict(yanchor="top", y=0.99, xanchor="right", x=0.99))
    return fig


@app.callback(Output('chart-by-cod', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_cod(indices):
    if not indices:
        return empty_figure('bar')
    df = MM.loc[indices]
    cod_cols = [c for c in COD_COLUMNS if c in df.columns]
    if not cod_cols:
        return empty_figure('bar')
    cod_sums = df[cod_cols].astype(int).sum()
    cod_df = pd.DataFrame({'Cause': [COD_DISPLAY_NAMES.get(c, c) for c in cod_sums.index],
                           'Count': cod_sums.values}).sort_values('Count', ascending=True)
    fig = px.bar(cod_df, x='Count', y='Cause', orientation='h', color='Count',
                 color_continuous_scale='YlOrRd', labels={'Count': 'Number of Incidents', 'Cause': ''})
    fig.update_layout(**CHART_LAYOUT)
    return fig


@app.callback(Output('chart-by-region', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_region(indices):
    if not indices:
        return empty_figure('pie')
    fig = px.pie(MM.loc[indices], values='Total_Dead_and_Missing', names='Region',
                 color_discrete_sequence=COLOR_SCHEME, hole=0.3)
    fig.update_layout(**CHART_LAYOUT)
    return fig


def _totals_pie(indices, cols, name, hole=0.4):
    df = MM.loc[indices]
    cols = [c for c in cols if c in df.columns]
    totals = df[cols].sum()
    fig = px.pie(pd.DataFrame({name: totals.index, 'Count': totals.values}), values='Count', names=name,
                 color_discrete_sequence=COLOR_SCHEME, hole=hole)
    fig.update_layout(**CHART_LAYOUT)
    return fig


@app.callback(Output('chart-by-sex', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_sex(indices):
    if not indices:
        return empty_figure('pie')
    return _totals_pie(indices, ['Females', 'Males', 'Unknown_Sex'], 'Sex')


@app.callback(Output('chart-by-age', 'figure'), Input('store-filter-indices', 'data'))
def update_chart_by_age(indices):
    if not indices:
        return empty_figure('pie')
    return _totals_pie(indices, ['Confirmed_Adults', 'Children', 'Unknown_Age_Status'], 'Age')


@app.callback(
    Output('download-csv', 'data'),
    Input('btn-download', 'n_clicks'), State('store-filter-indices', 'data'),
    prevent_initial_call=True,
)
def download_csv(n_clicks, indices):
    if not n_clicks or not indices:
        raise PreventUpdate
    return dcc.send_data_frame(MM.loc[indices].to_csv, "Missing_Migrants_Filtered.csv", index=False)


# Exposed for production servers, e.g. `gunicorn app:server`.
server = app.server

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 8050)), debug=False)
