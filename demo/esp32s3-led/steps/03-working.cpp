#include <Arduino.h>

#define LED_PIN 4

// 第 3 段：修好了，灯每 500ms 闪一次。

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  delay(300);
  Serial.printf("[boot] ESP32-S3, UART=115200, led_pin=%d\n", LED_PIN);
}

void loop() {
  digitalWrite(LED_PIN, HIGH);
  Serial.println("led=1");
  delay(500);
  digitalWrite(LED_PIN, LOW);
  Serial.println("led=0");
  delay(500);
}
