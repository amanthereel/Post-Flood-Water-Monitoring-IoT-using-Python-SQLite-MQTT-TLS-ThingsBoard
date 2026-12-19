// ThingsBoard OpenStreetMap widget -> Settings -> Markers -> "Color function".
// Add these data keys to the widget datasource: latitude, longitude, turbidity_ntu, ph, tds_ppm, flow_lpm, active
// Mirrors the alarm table: Critical = red, Warning/Major = amber, else green, inactive = grey.
var turb = Number(data['turbidity_ntu']), ph = Number(data['ph']), tds = Number(data['tds_ppm']);
var flow = Number(data['flow_lpm']);
if (data['active'] === false || data['active'] === 'false') { return '#7f7f7f'; }          // Node Inactive
if (turb > 200 || tds > 500 || ph < 6.5 || ph > 8.5) { return '#d62728'; }                  // Critical
if (turb > 50 || flow === 0) { return '#ff9f1c'; }                                         // Warning / Major
return '#2ca02c';                                                                           // normal
