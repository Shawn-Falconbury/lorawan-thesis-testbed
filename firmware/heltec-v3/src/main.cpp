#include <RadioLib.h>
#include <Preferences.h>
#include <SPI.h>
// Heltec WiFi LoRa 32 V3 (ESP32-S3 + SX1262) - Node 2
// pins: NSS=8, DIO1=14, RST=12, BUSY=13, SCK=9, MISO=11, MOSI=10
SX1262 radio = new Module(8, 14, 12, 13);
#include "secrets.h"   // OTAA credentials - untracked, see secrets.h.example
const LoRaWANBand_t Region = US915;
const uint8_t subBand = 2;
LoRaWANNode node(&radio, &Region, subBand);
Preferences store;
void halt(const char* msg, int16_t st){ Serial.print(msg); Serial.print(" state="); Serial.println(st); while(true){delay(1000);} }
void doJoin(){
  int16_t state = node.beginOTAA(joinEUI, devEUI, nwkKey, appKey);
  if (state != RADIOLIB_ERR_NONE) halt("beginOTAA failed", state);
  store.begin("lorawan", false);
  if (store.isKey("nonces")) { uint8_t buf[RADIOLIB_LORAWAN_NONCES_BUF_SIZE]; store.getBytes("nonces", buf, RADIOLIB_LORAWAN_NONCES_BUF_SIZE); node.setBufferNonces(buf); Serial.println("restored nonces from NVS"); }
  Serial.println("Joining (OTAA)...");
  for (int a=1; a<=6; a++){
    state = node.activateOTAA();
    if (state == RADIOLIB_LORAWAN_NEW_SESSION || state == RADIOLIB_LORAWAN_SESSION_RESTORED){
      uint8_t* persist = node.getBufferNonces(); store.putBytes("nonces", persist, RADIOLIB_LORAWAN_NONCES_BUF_SIZE);
      Serial.print("JOINED 1.1  DevAddr=0x"); Serial.println(node.getDevAddr(), HEX); return;
    }
    Serial.print("join attempt "); Serial.print(a); Serial.print(" state="); Serial.println(state); delay(8000);
  }
  halt("join failed after retries", state);
}
void setup(){
  Serial.begin(115200);
  unsigned long t0=millis(); while(!Serial && millis()-t0<4000){} delay(1500);
  Serial.println(); Serial.println("=== Heltec WiFi LoRa 32 V3 RadioLib LoRaWAN 1.1 node #2 ===");
  char b[17]; sprintf(b, "%016llX", (unsigned long long)devEUI); Serial.print("DevEUI=0x"); Serial.println(b);
  SPI.begin(9, 11, 10, 8);
  int16_t state = radio.begin(); if (state != RADIOLIB_ERR_NONE) halt("radio.begin failed", state);
  Serial.println("radio ok");
  doJoin();
  node.setADR(false); node.setDatarate(3);
  Serial.println("baseline set: ADR off, DR3 (SF7BW125)");
}
uint32_t up=0;
void loop(){
  uint8_t payload[12] = { 'T','H','E','S','I','S','-','H','E','L','T','2' };
  int16_t state = node.sendReceive(payload, sizeof(payload));
  Serial.print("uplink #"); Serial.print(++up); Serial.print(" state="); Serial.println(state);
  delay(30000);
}
