import json
import os
import sqlite3
from pathlib import Path

from flask import g
from sqlalchemy import select
from superset.app import create_app

BI_APP = create_app()

from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.extensions import appbuilder, db
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice

from build_data import build_database, PROJECT, SOURCES

RUNTIME = Path(os.environ['SIM_BI_RUNTIME'])
DATA = RUNTIME / 'analytics.sqlite'
USER = 'course'
BEFORE = '100.0 * SUM(before_count) / NULLIF(SUM(valid), 0)'
AFTER = '100.0 * SUM(after_count) / NULLIF(SUM(valid), 0)'
CHANGE = '100.0 * (SUM(after_count) - SUM(before_count)) / NULLIF(SUM(valid), 0)'


def column(name, label):
    return {'expressionType': 'SIMPLE', 'column': {'column_name': name}, 'sqlExpression': None,
            'aggregate': 'MAX', 'datasourceWarning': False, 'hasCustomLabel': True,
            'label': label, 'optionName': 'metric_' + name}


def sql_metric(expression, label, key):
    return {'expressionType': 'SQL', 'column': None, 'sqlExpression': expression,
            'aggregate': None, 'datasourceWarning': False, 'hasCustomLabel': True,
            'label': label, 'optionName': 'metric_' + key}


def one_or_new(model, **key):
    existing = db.session.execute(select(model).filter_by(**key)).scalar_one_or_none()
    if existing is not None:
        return existing
    result = model(**key)
    db.session.add(result)
    return result


def physical_dataset(database, table, column_labels):
    dataset = one_or_new(SqlaTable, table_name=table, database_id=database.id)
    dataset.database = database
    dataset.owners = [g.user]
    with sqlite3.connect(DATA) as con:
        fields = con.execute(f'PRAGMA table_info({table})').fetchall()
    existing = {c.column_name: c for c in dataset.columns}
    for _, name, kind, *_ in fields:
        field = existing.get(name)
        if field is None:
            field = TableColumn(column_name=name)
            dataset.columns.append(field)
        field.type = kind
        field.verbose_name = column_labels.get(name, name)
        field.groupby = True
        field.filterable = True
        field.is_dttm = False
    db.session.flush()
    return dataset


def chart(dataset, name, viz, fields, metrics, params, filters=None):
    plot = one_or_new(Slice, slice_name=name)
    plot.datasource_id = dataset.id
    plot.datasource_type = 'table'
    plot.datasource_name = dataset.table_name
    plot.viz_type = viz
    plot.owners = [g.user]
    form = {'datasource': f'{dataset.id}__table', 'viz_type': viz, 'slice_id': plot.id,
            'time_range': 'No filter', 'adhoc_filters': [], 'row_limit': 1000, **params}
    plot.params = json.dumps(form, ensure_ascii=False)
    query = {'time_range': 'No filter', 'columns': fields, 'metrics': metrics, 'row_limit': 1000,
             'filters': filters or [], 'extras': {'having': '', 'where': ''},
             'orderby': [], 'post_processing': []}
    plot.query_context = json.dumps({
        'datasource': {'id': dataset.id, 'type': 'table'}, 'force': False,
        'queries': [query], 'form_data': form, 'result_format': 'json', 'result_type': 'full',
    }, ensure_ascii=False)
    db.session.flush()
    # Include the ID allocated by the database for brand-new charts.
    form['slice_id'] = plot.id
    plot.params = json.dumps(form, ensure_ascii=False)
    return plot


def bars(dataset, name, axis, metrics, *, digits=',.0f', order=None):
    return chart(dataset, name, 'echarts_timeseries_bar', [axis], metrics, {
        'x_axis': axis, 'metrics': metrics, 'groupby': [], 'x_axis_sort_asc': True,
        'x_axis_sort_series': order or 'name', 'show_legend': len(metrics) > 1, 'show_value': True,
        'y_axis_format': digits, 'y_axis_bounds': [0, None], 'color_scheme': 'supersetColors',
        'rich_tooltip': True, 'show_empty_columns': True, 'reduce_x_ticks': False,
        'showTooltipTotal': False, 'tooltipSortByMetric': False,
    })


def board(name, slug, rows, intro, filters=None):
    dashboard = one_or_new(Dashboard, slug=slug)
    dashboard.dashboard_title = name
    dashboard.owners = [g.user]
    dashboard.published = True
    dashboard.slices = [p for row in rows for p, _ in row]
    base = ['ROOT_ID', 'GRID_ID']
    grid = {
        'DASHBOARD_VERSION_KEY': 'v2',
        'ROOT_ID': {'id': 'ROOT_ID', 'type': 'ROOT', 'children': ['GRID_ID']},
        'GRID_ID': {'id': 'GRID_ID', 'type': 'GRID', 'children': ['ROW-intro'], 'parents': ['ROOT_ID']},
        'HEADER_ID': {'id': 'HEADER_ID', 'type': 'HEADER', 'meta': {'text': name}},
        'ROW-intro': {'id': 'ROW-intro', 'type': 'ROW', 'children': ['MARKDOWN-intro'],
                      'parents': base, 'meta': {'background': 'BACKGROUND_TRANSPARENT'}},
        'MARKDOWN-intro': {'id': 'MARKDOWN-intro', 'type': 'MARKDOWN', 'children': [],
                           'parents': [*base, 'ROW-intro'],
                           'meta': {'width': 12, 'height': 9, 'code': intro}},
    }
    for i, row in enumerate(rows):
        row_key = f'ROW-sim-{i}'
        grid['GRID_ID']['children'].append(row_key)
        grid[row_key] = {'id': row_key, 'type': 'ROW', 'children': [], 'parents': base,
                         'meta': {'background': 'BACKGROUND_TRANSPARENT'}}
        for plot, width in row:
            node = f'CHART-sim-{plot.id}'
            grid[row_key]['children'].append(node)
            grid[node] = {'id': node, 'type': 'CHART', 'children': [], 'parents': [*base, row_key],
                          'meta': {'width': width, 'height': 41, 'chartId': plot.id,
                                   'uuid': str(plot.uuid), 'sliceName': plot.slice_name}}
    dashboard.position_json = json.dumps(grid, ensure_ascii=False)
    dashboard.json_metadata = json.dumps({
        'refresh_frequency': 0, 'timed_refresh_immune_slices': [], 'expanded_slices': {},
        'cross_filters_enabled': False, 'filter_scopes': {}, 'chart_configuration': {},
        'native_filter_configuration': filters or [],
    }, ensure_ascii=False)
    db.session.flush()
    return dashboard


def native_filters(dataset, plots):
    filters = []
    for name, label, default in [('zone', 'Условная зона', 'Жилая зона'),
                                 ('radius_m', 'Радиус, м', 300),
                                 ('day_type', 'Тип дня', 'Будни')]:
        configuration = {
            'id': f'NATIVE_FILTER-sim-{name}', 'name': label, 'filterType': 'filter_select',
            'targets': [{'datasetId': dataset.id, 'column': {'name': name}}],
            'defaultDataMask': {
                'extraFormData': {'filters': [{'col': name, 'op': 'IN', 'val': [default]}]},
                'filterState': {'value': [default], 'label': str(default)}, 'ownState': {},
            },
            'controlValues': {'enableEmptyFilter': False, 'defaultToFirstItem': False,
                              'multiSelect': False, 'searchAllOptions': False, 'inverseSelection': False},
            'cascadeParentIds': [], 'scope': {'rootPath': ['ROOT_ID'], 'excluded': []},
            'type': 'NATIVE_FILTER', 'chartsInScope': [plot.id for plot in plots], 'tabsInScope': [],
        }
        filters.append(configuration)
    return filters


def seed():
    build_database(DATA, PROJECT / 'data/metrics-1.csv')
    with BI_APP.test_request_context():
        users = appbuilder.sm
        owner = users.find_user(username=USER)
        if owner is None:
            owner = users.add_user(USER, 'Учебный', 'проект', 'course@localhost.invalid',
                                   users.find_role('Admin'), (RUNTIME / 'password').read_text().strip())
        if not owner:
            raise RuntimeError('Could not initialize the local dashboard account.')
        g.user = owner

        database = one_or_new(Database, database_name='Данные курсового проекта')
        database.set_sqlalchemy_uri(f'sqlite:///{DATA}')
        database.allow_dml = False
        database.allow_ctas = False
        database.allow_cvas = False
        database.expose_in_sqllab = False
        db.session.flush()

        seasons = physical_dataset(database, 'city_seasons', {'season': 'Сезон', 'trips_m': 'Млн поездок'})
        means = physical_dataset(database, 'city_averages', {'period': 'Период', 'daily_k': 'Тысяч в сутки'})
        peak = physical_dataset(database, 'city_peak', {'day': 'Дата', 'trips': 'Поездки за день'})
        availability = physical_dataset(database, 'availability',
                                        {'zone': 'Зона', 'day_type': 'Тип дня', 'time_window': 'Временное окно',
                                         'radius_m': 'Радиус, м', 'planned': 'Плановые пары',
                                         'valid': 'Валидные пары', 'before_count': 'Доступно до',
                                         'after_count': 'Доступно после'})
        one = bars(seasons, 'Число поездок за сезон, млн', 'season', [column('trips_m', 'Млн поездок')], digits=',.1f')
        two = bars(means, 'Среднее число поездок в сутки в 2021 году, тыс.', 'period',
                   [column('daily_k', 'Тысяч поездок в сутки')])
        max_metric = sql_metric('MAX(trips) / 1000.0', 'Тысяч поездок 14 августа', 'peak_day')
        three = chart(peak, 'Пик сезона 2021', 'big_number_total', [], [max_metric],
                      {'metric': max_metric, 'subheader': 'тыс. поездок за 14 августа 2021 года',
                       'y_axis_format': 'd', 'header_font_size': 0.35, 'subheader_font_size': 0.15})
        city = board(
            'Кикшеринг в Москве', 'sim-city',
            [[(one, 12)], [(two, 8), (three, 4)]],
            'Сезонные итоги показаны в миллионах поездок. В отдельном графике сравниваются два '
            'среднесуточных показателя за 2021 год. Карточка пика показывает поездки за конкретный день. '
            f'[Исследование за 2021 год]({SOURCES[2021]}) · [2024 год]({SOURCES[2024]}) · '
            f'[2025 год]({SOURCES[2025]})',
        )

        measures = [sql_metric(BEFORE, 'До, %', 'before_pct'), sql_metric(AFTER, 'После, %', 'after_pct')]
        profile = bars(availability, 'Доступность по временным окнам', 'time_window', measures, digits=',.1f')
        detail_measures = [
            sql_metric('SUM(valid)', 'Валидные пары', 'valid'),
            sql_metric('SUM(before_count)', 'Доступно до', 'before_count'),
            sql_metric('SUM(after_count)', 'Доступно после', 'after_count'),
            *measures, sql_metric(CHANGE, 'Прирост, п. п.', 'gain'),
        ]
        detail = chart(availability, 'Парные результаты сравнения', 'table', ['time_window'], detail_measures,
                       {'query_mode': 'aggregate', 'groupby': ['time_window'], 'metrics': detail_measures,
                        'order_by_cols': [], 'table_timestamp_format': 'smart_date', 'include_search': False,
                        'show_cell_bars': False, 'color_pn': False,
                        'column_config': {name: {'d3NumberFormat': ',.2f'} for name in
                                          ('До, %', 'После, %', 'Прирост, п. п.')}})
        model = board(
            'Доступность СИМ по данным модели', 'sim-availability',
            [[(profile, 12)], [(detail, 12)]],
            'Здесь используются синтетические снимки. Доступность рассчитана как доля валидных пар '
            'с хотя бы одним доступным самокатом. Разница между сценариями измеряется в процентных пунктах.',
            native_filters(availability, [profile, detail]),
        )
        db.session.commit()
        print(json.dumps({'dashboards': [city.slug, model.slug], 'charts': [one.id, two.id, three.id, profile.id, detail.id]}))


if __name__ == '__main__':
    seed()
