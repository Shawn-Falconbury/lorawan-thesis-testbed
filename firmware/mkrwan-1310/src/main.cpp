#include <MKRWAN.h>
LoRaModem modem;
void setup(){
  Serial.begin(115200);
  unsigned long t0=millis(); while(!Serial && millis()-t0<6000){}
  delay(500);
  Serial.println();
  Serial.println("=== MKR WAN 1310 diagnostic ===");
  if (!modem.begin(US915)) { Serial.println("modem.begin(US915) FAILED"); while(1){delay(1000);} }
  Serial.print("Module firmware version: "); Serial.println(modem.version());
  Serial.print("Factory DevEUI: "); Serial.println(modem.deviceEUI());
  Serial.println("=== diagnostic done ===");
}
void loop(){ delay(5000); }
