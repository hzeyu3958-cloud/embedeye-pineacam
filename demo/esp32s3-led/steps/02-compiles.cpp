#include <Arduino.h>

#define LED_PIN 4

// 第 2 段：编译过了，但灯不亮。缺 pinMode(LED_PIN, OUTPUT)。
// GPIO4 默认是高阻输入，digitalWrite 写进去电平出不来；
// 串口照样打印 led=1 / led=0，所以「串口说在闪」和「照片里灯是灭的」互相矛盾。

void setup() {
  Serial.begin(115200);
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
