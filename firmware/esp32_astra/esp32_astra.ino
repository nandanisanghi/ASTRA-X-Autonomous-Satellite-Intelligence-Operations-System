/*
  ASTRA-X hardware-in-the-loop sensor node (ESP32, Arduino framework)

  Sensors
    DS18B20  temperature  -> GPIO 4 (OneWire, 4.7k pull-up to 3V3)
    INA219   bus V / I    -> I2C SDA 21, SCL 22 (addr 0x40)
    MPU6050  IMU          -> I2C SDA 21, SCL 22 (addr 0x68)
    LED                   -> GPIO 2 (on-board): onboard (edge) alarm indicator

  Libraries (Arduino Library Manager)
    OneWire, DallasTemperature, Adafruit INA219, Adafruit MPU6050, Adafruit Unified Sensor
    PubSubClient (only if USE_MQTT = 1)

  Telemetry is sent as JSON every 500 ms, either by HTTP POST to
  http://<ASTRA_HOST>:8000/api/ingest (default) or MQTT topic astrax/telemetry.
  The ground server blends temperature into the OBC thermal channel and gyro-Z
  into the ADCS channel, so warming the DS18B20 with a finger or rotating the
  board produces a real anomaly that the AI must detect.

  The node also runs a tiny onboard "edge" check (fixed thresholds) that works
  with no ground link, mirroring the edge layer of the ASTRA-X architecture.
*/
#include <WiFi.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <Adafruit_INA219.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>

// ------------------------------------------------------------ configuration
const char* WIFI_SSID = "YOUR_WIFI";
const char* WIFI_PASS = "YOUR_PASSWORD";
const char* ASTRA_HOST = "192.168.1.100";   // PC running backend/main.py
const int   ASTRA_PORT = 8000;
const char* DEVICE_ID = "esp32-cubesat-01";
#define USE_MQTT 0
#if USE_MQTT
#include <PubSubClient.h>
const char* MQTT_TOPIC = "astrax/telemetry";
WiFiClient netClient;
PubSubClient mqtt(netClient);
#endif

const float EDGE_TEMP_LIMIT_C = 45.0;     // onboard fixed thresholds
const float EDGE_GYRO_LIMIT_DPS = 60.0;
const uint32_t PERIOD_MS = 500;

// ------------------------------------------------------------ sensors
OneWire oneWire(4);
DallasTemperature ds18b20(&oneWire);
Adafruit_INA219 ina219;
Adafruit_MPU6050 mpu;
bool haveINA = false, haveMPU = false;

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("WiFi");
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) { delay(250); Serial.print('.'); }
  Serial.println(WiFi.status() == WL_CONNECTED ? " connected" : " offline (edge mode only)");
}

void setup() {
  Serial.begin(115200);
  pinMode(2, OUTPUT);
  Wire.begin(21, 22);
  ds18b20.begin();
  ds18b20.setWaitForConversion(false);
  haveINA = ina219.begin();
  haveMPU = mpu.begin();
  if (haveMPU) { mpu.setGyroRange(MPU6050_RANGE_500_DEG); mpu.setFilterBandwidth(MPU6050_BAND_21_HZ); }
  Serial.printf("INA219 %s, MPU6050 %s\n", haveINA ? "ok" : "missing", haveMPU ? "ok" : "missing");
  connectWiFi();
#if USE_MQTT
  mqtt.setServer(ASTRA_HOST, 1883);
#endif
  ds18b20.requestTemperatures();
}

void loop() {
  static uint32_t last = 0;
  if (millis() - last < PERIOD_MS) return;
  last = millis();

  float tempC = ds18b20.getTempCByIndex(0);
  ds18b20.requestTemperatures();
  float busV = haveINA ? ina219.getBusVoltage_V() : 0;
  float curmA = haveINA ? ina219.getCurrent_mA() : 0;
  float gz = 0, ax = 0, ay = 0, az = 0;
  if (haveMPU) {
    sensors_event_t a, g, t;
    mpu.getEvent(&a, &g, &t);
    gz = g.gyro.z * 57.2958f;               // rad/s -> deg/s
    ax = a.acceleration.x / 9.81f; ay = a.acceleration.y / 9.81f; az = a.acceleration.z / 9.81f;
  }

  // ---- onboard edge layer: works without ground contact
  bool edgeAlarm = (tempC > EDGE_TEMP_LIMIT_C) || (fabs(gz) > EDGE_GYRO_LIMIT_DPS);
  digitalWrite(2, edgeAlarm ? (millis() / 150) % 2 : LOW);

  char body[320];
  snprintf(body, sizeof(body),
    "{\"device_id\":\"%s\",\"temp_c\":%.2f,\"bus_voltage_v\":%.3f,\"current_ma\":%.1f,"
    "\"gyro_z_dps\":%.2f,\"accel_x_g\":%.3f,\"accel_y_g\":%.3f,\"accel_z_g\":%.3f,\"edge_alarm\":%s}",
    DEVICE_ID, tempC, busV, curmA, gz, ax, ay, az, edgeAlarm ? "true" : "false");
  Serial.println(body);

  if (WiFi.status() != WL_CONNECTED) { connectWiFi(); return; }
#if USE_MQTT
  if (!mqtt.connected()) mqtt.connect(DEVICE_ID);
  mqtt.publish(MQTT_TOPIC, body);
  mqtt.loop();
#else
  HTTPClient http;
  String url = String("http://") + ASTRA_HOST + ":" + ASTRA_PORT + "/api/ingest";
  http.begin(url);
  http.addHeader("Content-Type", "application/json");
  http.setTimeout(400);
  int code = http.POST((uint8_t*)body, strlen(body));
  if (code != 200) Serial.printf("ingest HTTP %d\n", code);
  http.end();
#endif
}
