import json
import os
import sqlite3
from importlib import import_module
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

data_builder = import_module('10_build_data')

RUNTIME = Path(os.environ['SIM_BI_RUNTIME'])
DATA = RUNTIME / 'analytics.sqlite'
USER = 'course'
# доля -> сумма доступных пар, делённая на сумму валидных после фильтров
# NULLIF возвращает пустое значение, если знаменатель равен нулю
BEFORE = '100.0 * SUM(before_count) / NULLIF(SUM(valid), 0)'
AFTER = '100.0 * SUM(after_count) / NULLIF(SUM(valid), 0)'
CHANGE = '100.0 * (SUM(after_count) - SUM(before_count)) / NULLIF(SUM(valid), 0)'
COMPLETENESS = '100.0 * SUM(valid) / NULLIF(SUM(planned), 0)'


# задаём показатель для готового значения из столбца таблицы
# name -> имя поля. label -> подпись, которую увидит пользователь
def column(name, label):
    return {'expressionType': 'SIMPLE', 'column': {'column_name': name}, 'sqlExpression': None,
            'aggregate': 'MAX', 'datasourceWarning': False, 'hasCustomLabel': True,
            'label': label, 'optionName': 'metric_' + name}


# задаём показатель по SQL-выражению, например долю доступных пар
def sql_metric(expression, label, key):
    return {'expressionType': 'SQL', 'column': None, 'sqlExpression': expression,
            'aggregate': None, 'datasourceWarning': False, 'hasCustomLabel': True,
            'label': label, 'optionName': 'metric_' + key}


# ищем существующую запись по переданным полям или создаём новую
def one_or_new(model, **key):
    existing = db.session.execute(select(model).filter_by(**key)).scalar_one_or_none()
    if existing is not None:
        return existing
    result = model(**key)
    db.session.add(result)
    return result


# подключаем таблицу SQLite как источник для графиков Superset
# column_labels -> названия полей в интерфейсе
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


# создаём или обновляем график и сохраняем настройки запроса
# viz -> тип графика. previous -> старое название для обновления графика
def chart(dataset, name, viz, fields, metrics, params, *, previous=None):
    plot = db.session.execute(select(Slice).filter_by(slice_name=name)).scalar_one_or_none()
    if plot is None:
        plot = one_or_new(Slice, slice_name=previous or name)
        plot.slice_name = name
    plot.datasource_id = dataset.id
    plot.datasource_type = 'table'
    plot.datasource_name = dataset.table_name
    plot.viz_type = viz
    plot.owners = [g.user]
    form = {'datasource': f'{dataset.id}__table', 'viz_type': viz, 'slice_id': plot.id,
            'time_range': 'No filter', 'adhoc_filters': [], 'row_limit': 1000, **params}
    plot.params = json.dumps(form, ensure_ascii=False)
    query = {'time_range': 'No filter', 'columns': fields, 'metrics': metrics, 'row_limit': 1000,
             'filters': [], 'extras': {'having': '', 'where': ''},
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


# задаём столбчатый график, подписи осей и формат чисел
def bars(dataset, name, axis, metrics, *, x_title, y_title, digits=',.0f',
         upper=None, previous=None):
    return chart(dataset, name, 'echarts_timeseries_bar', [axis], metrics, {
        'x_axis': axis, 'metrics': metrics, 'groupby': [], 'x_axis_sort_asc': True,
        'sort_series_type': 'name', 'sort_series_ascending': True,
        'show_legend': len(metrics) > 1, 'show_value': True,
        'x_axis_force_categorical': True, 'x_axis_title': f'X — {x_title}', 'x_axis_title_margin': 30,
        'y_axis_title': f'Y — {y_title}', 'y_axis_title_margin': 45, 'y_axis_title_position': 'Left',
        'y_axis_format': digits, 'y_axis_bounds': [0, upper], 'truncate_y_axis': upper is not None,
        'color_scheme': 'supersetColors',
        'rich_tooltip': True, 'show_empty_columns': True, 'reduce_x_ticks': False,
        'showTooltipTotal': False, 'tooltipSortByMetric': False,
    }, previous=previous)


# собираем страницу дашборда из строк с графиками и пояснений
# slug -> часть адреса. rows -> графики по строкам с указанием ширины
def board(name, slug, rows, intro, filters=None, *, intro_height=16, notes_before=None):
    dashboard = one_or_new(Dashboard, slug=slug)
    dashboard.dashboard_title = name
    dashboard.owners = [g.user]
    dashboard.published = True
    dashboard.slices = [p for row in rows for p, _ in row]
    base = ['ROOT_ID', 'GRID_ID']
    grid = {
        'DASHBOARD_VERSION_KEY': 'v2',
        'ROOT_ID': {'id': 'ROOT_ID', 'type': 'ROOT', 'children': ['GRID_ID']},
        'GRID_ID': {'id': 'GRID_ID', 'type': 'GRID', 'children': [], 'parents': ['ROOT_ID']},
        'HEADER_ID': {'id': 'HEADER_ID', 'type': 'HEADER', 'meta': {'text': name}},
    }

    # добавляем текстовый блок на всю ширину строки
    def add_note(key, text, height):
        row_key, note_key = f'ROW-{key}', f'MARKDOWN-{key}'
        grid['GRID_ID']['children'].append(row_key)
        grid[row_key] = {'id': row_key, 'type': 'ROW', 'children': [note_key], 'parents': base,
                         'meta': {'background': 'BACKGROUND_TRANSPARENT'}}
        grid[note_key] = {'id': note_key, 'type': 'MARKDOWN', 'children': [], 'parents': [*base, row_key],
                          'meta': {'width': 12, 'height': height, 'code': text}}

    add_note('intro', intro, intro_height)
    notes_before = notes_before or {}
    for i, row in enumerate(rows):
        if i in notes_before:
            add_note(f'note-{i}', notes_before[i], 11)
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


# добавляем фильтры по зоне, типу дня и радиусу
# all_radii -> график, который всегда сравнивает все радиусы
def native_filters(dataset, plots, *, all_radii):
    filters = []
    for name, label, default in [('zone', 'Условная зона', 'Жилая зона'),
                                 ('radius_m', 'Радиус, м', 300),
                                 ('day_type', 'Тип дня', 'Будни')]:
        excluded = [all_radii.id] if name == 'radius_m' else []
        configuration = {
            'id': f'NATIVE_FILTER-sim-{name}', 'name': label, 'filterType': 'filter_select',
            'targets': [{'datasetId': dataset.id, 'column': {'name': name}}],
            'defaultDataMask': {
                'extraFormData': {'filters': [{'col': name, 'op': 'IN', 'val': [default]}]},
                'filterState': {'value': [default], 'label': str(default)}, 'ownState': {},
            },
            'controlValues': {'enableEmptyFilter': False, 'defaultToFirstItem': False,
                              'multiSelect': False, 'searchAllOptions': False, 'inverseSelection': False},
            'cascadeParentIds': [], 'scope': {'rootPath': ['ROOT_ID'], 'excluded': excluded},
            'type': 'NATIVE_FILTER', 'chartsInScope': [plot.id for plot in plots if plot.id not in excluded],
            'tabsInScope': [],
        }
        filters.append(configuration)
    return filters


# показываем опубликованные городом итоги, средние за сутки и максимум за один день
def city_dashboard(database):
    totals = physical_dataset(database, 'city_totals_2021', {'period': 'Период', 'trips_m': 'Поездки, млн'})
    seasons = physical_dataset(database, 'city_seasons', {'season': 'Год сезона', 'trips_m': 'Поездки, млн'})
    means = physical_dataset(database, 'city_averages', {'period': 'Период', 'daily_k': 'Поездки в сутки, тыс.'})
    peak = physical_dataset(database, 'city_peak', {'day': 'Дата', 'trips': 'Поездки за день'})
    comparison = bars(totals, '2021 год. Сколько поездок было за август и за весь сезон', 'period',
                      [column('trips_m', 'Поездки, млн')], digits=',.1~f',
                      x_title='Период 2021 года', y_title='Поездки за период, млн')
    trend = bars(seasons, 'Всего поездок за сезон: 2021, 2024 и 2025', 'season',
                 [column('trips_m', 'Поездки, млн')], digits=',.1~f',
                 x_title='Год сезона', y_title='Поездки за сезон, млн',
                 previous='Число поездок за сезон, млн')
    average = bars(means, '2021 год. Сколько поездок было в среднем за одни сутки', 'period',
                   [column('daily_k', 'Поездки в сутки, тыс.')],
                   x_title='Дни, по которым считали среднее', y_title='Среднее за сутки, тыс. поездок',
                   previous='Среднее число поездок в сутки в 2021 году, тыс.')
    peak_metric = sql_metric('MAX(trips)', 'Поездки за 14 августа', 'peak_day')
    day = chart(peak, 'Рекорд за одни сутки', 'big_number_total', [], [peak_metric], {
        'metric': peak_metric, 'subheader': 'поездок за 14 августа 2021 года',
        'y_axis_format': ',d', 'header_font_size': 0.30, 'subheader_font_size': 0.15,
    }, previous='Пик сезона 2021')
    return board(
        'Кикшеринг в Москве', 'sim-city',
        [[(comparison, 12)], [(average, 8), (day, 4)], [(trend, 12)]],
        '**Сезон включает август.** В 2021 году за весь сезон состоялось **8,6 млн поездок**, '
        'из них **1,8 млн** в августе. Итоги приведены по опубликованным округлённым значениям.\n\n'
        f'[Исследование за 2021 год]({data_builder.SOURCES[2021]}) · [2024 год]({data_builder.SOURCES[2024]}) · '
        f'[2025 год]({data_builder.SOURCES[2025]})',
        intro_height=13,
        notes_before={
            1: '**Почему среднее в августе выше?** В августе было **59 тыс. поездок за день** '
               'в среднем. При подсчёте среднего за весь сезон учитываются и менее активные дни '
               'других месяцев, поэтому среднее ниже — **35 тыс. за день**.',
        },
    )


# показываем расчёты модели до и после переноса, полноту и влияние радиуса
def model_dashboard(database):
    availability = physical_dataset(
        database, 'availability',
        {'zone': 'Зона', 'day_type': 'Тип дня', 'time_window': 'Временное окно',
         'radius_m': 'Радиус, м', 'planned': 'Плановые пары', 'valid': 'Валидные пары',
         'before_count': 'Доступно до', 'after_count': 'Доступно после'},
    )
    profile = bars(availability, 'Доступность до и после переноса по времени суток', 'time_window', [
        sql_metric(BEFORE, 'До переноса', 'before_pct'), sql_metric(AFTER, 'После переноса', 'after_pct'),
    ], x_title='Время суток', y_title='Доступные пары, %', digits=',.2~f', upper=100,
        previous='Доступность по временным окнам')
    radius = bars(availability, 'Влияние радиуса на эффект переноса', 'radius_m', [
        sql_metric(CHANGE, 'Прирост, п. п.', 'gain'),
    ], x_title='Радиус поиска, м', y_title='Прирост, п. п.', digits=',.2~f')
    completeness = bars(availability, 'Полнота наблюдений по времени суток', 'time_window', [
        sql_metric(COMPLETENESS, 'Валидные от запланированных, %', 'completeness'),
    ], x_title='Время суток', y_title='Валидные пары, %', digits=',.1~f', upper=100)
    detail_measures = [
        sql_metric('SUM(valid)', 'Валидные пары', 'valid'),
        sql_metric('SUM(before_count)', 'Доступно до', 'before_count'),
        sql_metric('SUM(after_count)', 'Доступно после', 'after_count'),
        sql_metric(BEFORE, 'До, %', 'before_pct'), sql_metric(AFTER, 'После, %', 'after_pct'),
        sql_metric(CHANGE, 'Прирост, п. п.', 'gain'),
    ]
    detail = chart(availability, 'Проверка расчёта по числу наблюдений', 'table', ['time_window'], detail_measures,
                   {'query_mode': 'aggregate', 'groupby': ['time_window'], 'metrics': detail_measures,
                    'order_by_cols': [], 'table_timestamp_format': 'smart_date', 'include_search': False,
                    'show_cell_bars': False, 'color_pn': False,
                    'column_config': {name: {'d3NumberFormat': ',.2f'} for name in
                                      ('До, %', 'После, %', 'Прирост, п. п.')}},
                   previous='Парные результаты сравнения')
    return board(
        'Доступность СИМ по данным модели', 'sim-availability',
        [[(profile, 12)], [(radius, 6), (completeness, 6)], [(detail, 12)]],
        '**Имитационный эксперимент.** Доступность — доля валидных проверок, в которых '
        'в заданном радиусе есть хотя бы один свободный самокат. Валидная проверка — та, для которой '
        'известно состояние парка. Полнота показывает долю таких проверок от всех запланированных.\n\n'
        '**Влияние радиуса** сравнивает 150, 300 и 500 м сразу по всем временным окнам '
        'выбранного типа дня и зоны. Остальные графики и таблица показывают выбранный радиус. '
        'При 500 м обе контрольные точки охватывают все площадки, поэтому прирост равен нулю.',
        native_filters(availability, [profile, radius, completeness, detail], all_radii=radius),
        intro_height=17,
    )


# собираем SQLite, подключаем учебную учётную запись и сохраняем оба дашборда
def seed():
    data_builder.build_database(DATA, data_builder.PROJECT / 'data/metrics-1.csv')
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

        city = city_dashboard(database)
        model = model_dashboard(database)
        db.session.commit()
        print(json.dumps({'dashboards': [city.slug, model.slug],
                          'charts': [plot.id for plot in [*city.slices, *model.slices]]}))


if __name__ == '__main__':
    seed()
