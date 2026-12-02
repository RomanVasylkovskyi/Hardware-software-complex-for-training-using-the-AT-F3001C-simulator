/**
 * Labels, units and formats of the /ws/telemetry fields, shared by the student page
 * (js/student_values.js) and the charts page (js/charts.js).
 */
(function () {
  'use strict';

  // [key, label, unit, format]. format: number of decimals, or 'ratio' | 'pct' | 'bool' |
  // 'mmss' | 'clock' | 'iso' | 'text'.
  const TELEMETRY_GROUPS = [
    ['status', 'Зв’язок із симулятором', [
      ['connection', 'Стан', '', 'text'],
      ['packet_rate_hz', 'Частота пакетів', 'Hz', 1],
      ['packets_received', 'Отримано пакетів', '', 0],
      ['packets_dropped', 'Відкинуто', '', 0],
      ['packets_corrupted', 'Пошкоджено', '', 0],
      ['packet_loss_rate', 'Втрати', '', 'ratio'],
      ['time_since_last_packet_sec', 'Від останнього пакета', 's', 1],
      ['last_packet_time', 'Останній пакет', '', 'iso'],
      ['replay_mode', 'Реплей', '', 'bool'],
      ['replay_progress_pct', 'Прогрес реплею', '', 'pct'],
      ['channel_freshness', 'Канали X-Plane', '', 'channels'],
      ['errors', 'Помилки', '', 'list'],
    ]],
    ['speeds', 'Швидкості', [
      ['indicated_airspeed_kt', 'IAS', 'kt', 0],
      ['true_airspeed_kt', 'TAS', 'kt', 0],
      ['equivalent_airspeed_kt', 'EAS', 'kt', 0],
      ['groundspeed_kt', 'GS', 'kt', 0],
      ['indicated_airspeed_mph', 'IAS, mph', 'mph', 0],
      ['true_airspeed_mph', 'TAS, mph', 'mph', 0],
      ['groundspeed_mph', 'GS, mph', 'mph', 0],
    ]],
    ['attitude', 'Положення', [
      ['pitch_deg', 'Тангаж', '°', 1],
      ['roll_deg', 'Крен', '°', 1],
      ['heading_mag_deg', 'Курс магн.', '°', 0],
      ['heading_true_deg', 'Курс істин.', '°', 0],
    ]],
    ['position', 'Висота і координати', [
      ['altitude_msl_ft', 'Висота MSL', 'ft', 0],
      ['altitude_agl_ft', 'Висота AGL', 'ft', 0],
      ['altitude_ind_ft', 'Висота прилад.', 'ft', 0],
      ['on_runway', 'Над ЗПС', '', 'bool'],
      ['barometer_setting_inhg', 'QNH, inHg', 'inHg', 2],
      ['barometer_setting_hpa', 'QNH, hPa', 'hPa', 0],
      ['latitude', 'Широта', '°', 5],
      ['longitude', 'Довгота', '°', 5],
    ]],
    ['dynamics', 'Динаміка', [
      ['vertical_speed_fpm', 'Верт. швидкість', 'fpm', 0],
      ['g_load_normal', 'Перевантаж. Nz', 'g', 2],
      ['g_load_axial', 'Перевантаж. Nx', 'g', 2],
      ['g_load_side', 'Перевантаж. Ny', 'g', 2],
      ['aoa_alpha_deg', 'Кут атаки', '°', 1],
      ['sideslip_beta_deg', 'Ковзання', '°', 1],
      ['hpath_deg', 'Шлях гориз.', '°', 0],
      ['vpath_deg', 'Шлях верт.', '°', 1],
      ['mach_number', 'Число Маха', 'M', 3],
    ]],
    ['controls', 'Органи керування', [
      ['elevator', 'Кермо висоти', '', 2],
      ['aileron', 'Елерони', '', 2],
      ['rudder', 'Кермо напрямку', '', 2],
      ['elevator_trim', 'Трим висоти', '', 2],
      ['aileron_trim', 'Трим елеронів', '', 2],
      ['rudder_trim', 'Трим напрямку', '', 2],
      ['flap_ratio', 'Закрилки', '', 'ratio'],
      ['gear_ratio', 'Шасі', '', 'ratio'],
      ['slat_ratio', 'Передкрилки', '', 'ratio'],
      ['speedbrake_ratio', 'Повітр. гальма', '', 'ratio'],
    ]],
    ['engine', 'Двигун', [
      ['throttle_ratio', 'РУД', '', 'ratio'],
      ['rpm', 'Оберти', 'rpm', 0],
      ['engine_power_ratio', 'Потужність', '', 'ratio'],
      ['egt_degc', 'EGT', '°C', 0],
      ['oil_temp_degc', 'Темп. оливи', '°C', 0],
      ['oil_pressure_psi', 'Тиск оливи', 'psi', 1],
      ['fuel_flow_gph', 'Витрата, gal/h', 'gal/h', 1],
      ['fuel_flow_pph', 'Витрата, lb/h', 'lb/h', 1],
      ['fuel_quantity_gal', 'Паливо', 'gal', 1],
    ]],
    ['autopilot', 'Автопілот і навігація', [
      ['ap_engaged', 'Автопілот', '', 'bool'],
      ['fd_active', 'Директор', '', 'bool'],
      ['heading_mode', 'Режим HDG', '', 'text'],
      ['altitude_mode', 'Режим ALT', '', 'text'],
      ['nav_mode', 'Режим NAV', '', 'text'],
      ['approach_mode', 'Режим APR', '', 'text'],
      ['target_altitude_ft', 'Задана висота', 'ft', 0],
      ['target_heading_deg', 'Заданий курс', '°', 0],
      ['target_course_deg', 'Курс CRS', '°', 0],
      ['target_speed_kt', 'Задана швидк.', 'kt', 0],
      ['target_vvi_fpm', 'Задана Vy', 'fpm', 0],
      ['fd_pitch_deg', 'FD тангаж', '°', 1],
      ['fd_roll_deg', 'FD крен', '°', 1],
      ['nav_id', 'Маяк', '', 'text'],
      ['nav_distance_nm', 'Відстань', 'NM', 1],
      ['nav_bearing_deg', 'Пеленг', '°', 0],
    ]],
    ['flight_times', 'Час', [
      ['total_time_sec', 'Час сесії', '', 'mmss'],
      ['zulu_time_sec', 'Час UTC', '', 'clock'],
      ['local_time_sec', 'Місцевий час', '', 'clock'],
      ['frame_rate_fps', 'FPS симулятора', '', 0],
    ]],
  ];

  // Per-group metadata (signal quality, timestamps), not shown to the student.
  const GROUP_META_KEYS = new Set(['quality', 'last_update']);
  // Flat compatibility aliases added by the gateway (see aggregator.normalize_telemetry).
  const FLAT_ALIASES = new Set([
    'engine_rpm', 'oil_temp_c', 'oil_press_psi', 'egt_c', 'fuel_qty_gal', 'time_sec',
    'elevator_stick', 'quality', 'last_update', 'timestamp',
  ]);

  const ANALYTICS_SECTIONS = [
    ['flight_phase', 'Фаза польоту'],
    ['stabilized_approach', 'Стабілізований захід'],
    ['warnings', 'Попередження'],
    ['landing_score', 'Оцінка посадки'],
  ];

  // Labels for analytics keys (path segments and leaves). Unknown keys are shown raw.
  const ANALYTICS_LABELS = {
    phase: 'Фаза', is_airborne: 'У повітрі', on_approach: 'На заході',
    status: 'Статус', evaluated: 'Оцінено', error: 'Помилка', message: 'Повідомлення',
    is_stabilized: 'Стабілізований', gate_applied: 'Ворота застосовано',
    gate_altitude_ft: 'Висота воріт', is_below_gate: 'Нижче воріт',
    altitude_agl_ft: 'Висота AGL', failed_rules: 'Порушені правила',
    missing_telemetry: 'Бракує даних', rules: 'Правило', pass: 'Виконано',
    sink_rate: 'Зниження', airspeed: 'Швидкість', flaps: 'Закрилки',
    landing_gear: 'Шасі', bank_angle: 'Крен',
    actual_vsi_fpm: 'Vy факт.', sink_rate_fpm: 'Зниження', max_allowed_fpm: 'Vy макс.',
    actual_ias_kt: 'IAS факт.', target_ias_kt: 'IAS цільова', min_allowed_kt: 'IAS мін.',
    max_allowed_kt: 'IAS макс.', actual_flap_ratio: 'Закрилки факт.',
    required_min_flap_ratio: 'Закрилки мін.', actual_gear_ratio: 'Шасі факт.',
    actual_roll_deg: 'Крен факт.', max_allowed_deg: 'Крен макс.',
    active_warnings: 'Активні', has_warnings: 'Є попередження', warning_count: 'Кількість',
    active: 'Активне', severity: 'Рівень', reason: 'Причина',
    vertical_speed_fpm: 'Vy', score: 'Бал', landing_score: 'Бал', rating: 'Оцінка',
    touchdown_time_sec: 'Час торкання', breakdown: 'Складова',
    vertical_speed: 'Верт. швидкість', vertical_g_force: 'Перевантаження',
    centerline_offset: 'Відхилення від осі', roll_angle: 'Крен',
    touchdown_vsi_fpm: 'Vy торкання', touchdown_g_load: 'G торкання',
    centerline_offset_m: 'Відхилення', roll_at_touchdown_deg: 'Крен торкання',
    category: 'Категорія', calculation_method: 'Метод',
    touchdown_id: 'Торкання №', detection_method: 'Метод виявлення',
    vfe_kt: 'VFE', flap_deg: 'Закрилки',
    ils_deviation: 'ILS', localizer_dots: 'Курсовий маяк, точки', glideslope_dots: 'Глісада, точки',
    max_allowed_dots: 'Допустимо, точки', min_agl_ft: 'Нижня межа',
  };
  // Path segments that only group children and add nothing to the label.
  const SILENT_SEGMENTS = new Set(['details', 'breakdown']);

  // Unit and decimals inferred from the analytics key suffix.
  const SUFFIX_FORMATS = [
    ['_fpm', 'fpm', 0], ['_kt', 'kt', 0], ['_deg', '°', 1], ['_ft', 'ft', 0],
    ['_m', 'm', 1], ['_sec', 's', 1], ['_g_load', 'g', 2], ['_ratio', '', 'ratio'],
  ];

  window.TelemetryFields = Object.freeze({
    TELEMETRY_GROUPS, GROUP_META_KEYS, FLAT_ALIASES, ANALYTICS_SECTIONS, ANALYTICS_LABELS, SILENT_SEGMENTS, SUFFIX_FORMATS,
  });
})();
