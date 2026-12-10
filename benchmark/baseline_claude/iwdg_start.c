#include "stm32h5xx.h"
void iwdg_start(void) {
    IWDG->KR = 0xCCCC;
    IWDG->KR = 0x5555;
    IWDG->PR = 0;
    IWDG->RLR = 1000;
    while (IWDG->SR) {}
    IWDG->KR = 0xAAAA;
}
void iwdg_refresh(void) {
    IWDG->KR = 0xAAAA;
}
