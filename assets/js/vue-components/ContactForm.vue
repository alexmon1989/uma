<template>
    <div>
        <div v-if="serverErrors && serverErrors.length" class="alert alert-danger fade show g-my-20" role="alert">
            <h4 class="h5">
                <i class="fa fa-minus-circle"></i>
                {{ translations.errorsFounded }}
            </h4>
            <ul class="u-alert-list g-mt-10">
                <li v-for="(error, index) in serverErrors" :key="index">{{ error }}</li>
            </ul>
        </div>

        <form @submit.prevent="sendMessage" v-if="!sended">
            <div class="row">
                <div :class="{'u-has-error-v1': errors.has('username') }" class="col-md-6 form-group g-mb-20">
                    <label class="g-color-gray-dark-v2 g-font-size-13">{{ translations.username }}:</label>
                    <input v-validate="'required'" data-vv-as="Имя" v-model="username" name="username"
                           :disabled="processing"
                           class="form-control form-control-md g-brd-gray-light-v7 g-rounded-4 g-px-14 g-pt-10 g-pb-11 g-brd-primary--focus"
                           type="text">
                    <small v-show="errors.has('username')" class="form-control-feedback">{{ translations.validationErrors[errors.firstRule('username')] }}
                    </small>
                </div>

                <div :class="{'u-has-error-v1': errors.has('email') }" class="col-md-6 form-group g-mb-20">
                    <label class="g-color-gray-dark-v2 g-font-size-13">Email:</label>
                    <input v-validate="'required|email'" data-vv-as="Email" v-model="email" name="email"
                           :disabled="processing"
                           class="form-control form-control-md g-brd-gray-light-v7 g-rounded-4 g-px-14 g-pt-10 g-pb-11 g-brd-primary--focus"
                           type="email">
                    <small v-show="errors.has('email')" class="form-control-feedback">{{ translations.validationErrors[errors.firstRule('email')] }}
                    </small>
                </div>

                <div class="col-md-12 form-group g-mb-20">
                    <label class="g-color-gray-dark-v2 g-font-size-13">{{ translations.subject }}:</label>
                    <input name="subject" v-model="subject" :disabled="processing"
                           class="form-control form-control-md g-brd-gray-light-v7 g-rounded-4 g-px-14 g-pt-10 g-pb-11 g-brd-primary--focus"
                           type="text">
                </div>

                <div :class="{'u-has-error-v1': errors.has('message') }" class="col-md-12 form-group g-mb-25">
                    <label class="g-color-gray-dark-v2 g-font-size-13">{{ translations.message }}:</label>
                    <textarea v-validate="'required|min:20'" :disabled="processing" data-vv-as="Сообщение"
                              v-model="message"
                              name="message"
                              class="form-control form-control-md g-brd-gray-light-v7 g-rounded-4 g-px-14 g-pt-10 g-pb-11 g-brd-primary--focus g-resize-none"
                              rows="7"></textarea>
                    <small v-show="errors.has('message')" class="form-control-feedback">{{ translations.validationErrors[errors.firstRule('message')] }}
                    </small>
                </div>
            </div>

            <button class="btn u-btn-primary rounded-3 g-py-10 g-px-20" type="submit" :disabled="processing"
                    role="button">
                {{ translations.sendMessage }}
            </button>

        </form>
        <p class="g-font-size-16 text-success" v-else>{{ translations.formSended }}</p>
    </div>
</template>

<script>
    import axios from '../axios-config';
    import qs from 'qs';

    export default {
        props: ['langCode'],
        data() {
            return {
                username: '',
                email: '',
                subject: '',
                message: '',
                sended: false,
                processing: false,
                serverErrors: [],
                translations: {
                    formSended: gettext('Форму було відправлено. Ми відповимо вам найближчим часом.'),
                    errorsFounded: gettext('Знайдено помилки!'),
                    username: gettext('Ім\'я'),
                    subject: gettext('Тема'),
                    message: gettext('Повідомлення'),
                    sendMessage: gettext('Відправити повідомлення'),
                    serverError: gettext('Помилка звернення до сервера. Спробуйте, будь-ласка, пізніше.'),
                    rateLimitError: gettext('Забагато запитів. Будь-ласка, зачекайте перед повторною спробою.'),
                    validationErrors: {
                        required: gettext('Обов\'язкове поле для заповнення'),
                        email: gettext('Введіть вірну E-Mail адресу'),
                        min: gettext('Мінімальна довжина повідомлення має складати не менше 20 символів'),
                    },
                },
            }
        },
        methods: {
            formatValidationErrors(errors) {
                const fieldLabels = {
                    username: this.translations.username,
                    email: 'Email',
                    subject: this.translations.subject,
                    message: this.translations.message,
                };
                const result = [];
                Object.keys(errors).forEach(field => {
                    const messages = errors[field];
                    if (!Array.isArray(messages)) return;
                    const label = fieldLabels[field];
                    messages.forEach(msg => {
                        result.push(label ? `${label}: ${msg}` : msg);
                    });
                });
                return result;
            },
            extractServerErrors(error) {
                const response = error && error.response;
                if (!response) {
                    return [this.translations.serverError];
                }
                if (response.status === 429) {
                    return [this.translations.rateLimitError];
                }
                const data = response.data || {};
                if (data.errors) {
                    const validationErrors = this.formatValidationErrors(data.errors);
                    return validationErrors.length ? validationErrors : [this.translations.serverError];
                }
                if (data.error) {
                    return [data.error];
                }
                return [this.translations.serverError];
            },
            sendMessage() {
                this.serverErrors = [];
                this.$validator.validateAll().then(result => {
                    if (!result) return;
                    this.processing = true;
                    axios.post('/' + this.langCode + '/contacts/send/', qs.stringify({
                        username: this.username,
                        email: this.email,
                        subject: this.subject,
                        message: this.message,
                    }))
                        .then(() => {
                            this.serverErrors = [];
                            this.sended = true;
                            this.processing = false;
                        })
                        .catch(e => {
                            this.serverErrors = this.extractServerErrors(e);
                            this.processing = false;
                        });
                });
            },
        }
    }
</script>

<style scoped>
</style>