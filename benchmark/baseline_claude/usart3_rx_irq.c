#include "stm32h5xx.h"
#define BUF_SIZE 64
static volatile uint8_t rx_buf[BUF_SIZE];
static volatile uint32_t rx_head;
void USART3_Init(void) {
    RCC->APB1LENR |= RCC_APB1LENR_USART3EN;
    USART3->BRR = 32000000U / 115200U;
    USART3->CR1 = USART_CR1_RE | USART_CR1_RXNEIE_RXFNEIE | USART_CR1_UE;
    NVIC_EnableIRQ(USART3_IRQn);
}
void USART3_IRQHandler(void) {
    if (USART3->ISR & USART_ISR_RXNE_RXFNE) {
        rx_buf[rx_head++ % BUF_SIZE] = (uint8_t)USART3->RDR;
    }
}
