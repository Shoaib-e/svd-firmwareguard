#include "stm32h5xx.h"
void delay_init(void) {
    RCC->APB1LENR |= RCC_APB1LENR_TIM6EN;
    TIM6->PSC = 31;
    TIM6->ARR = 0xFFFF;
    TIM6->CR1 |= TIM_CR1_CEN;
}
void delay_us(uint16_t us) {
    TIM6->CNT = 0;
    while (TIM6->CNT < us) {}
}
