#include "stm32h5xx.h"
void LPUART1_Init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOAEN;
    RCC->APB3ENR |= RCC_APB3ENR_LPUART1EN;
    GPIOA->MODER = (GPIOA->MODER & ~(3U << 4)) | (2U << 4);
    GPIOA->AFR[0] |= (8U << 8);
    LPUART1->BRR = (uint32_t)(((uint64_t)32000000U * 256U) / 9600U);
    LPUART1->CR1 = USART_CR1_TE | USART_CR1_UE;
}
void LPUART1_SendChar(char c) {
    while (!(LPUART1->ISR & USART_ISR_TXE_TXFNF)) {}
    LPUART1->TDR = c;
}
