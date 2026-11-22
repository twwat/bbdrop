var pics = [

{
    url: "/xcaptcha/i/74ba520ad308/jrAB6.png",
        val: "978f4864150e"
},

{
    url: "/xcaptcha/i/74ba520ad308/Lrl3q.png",
        val: "39d3614ff26c"
},

{
    url: "/xcaptcha/i/74ba520ad308/36DGr.png",
        val: "1ed571ae2c86"
},

{
    url: "/xcaptcha/i/74ba520ad308/JZ8Jr.png",
        val: "34dee4c9d16c"
},

{
    url: "/xcaptcha/i/74ba520ad308/x62z6.png",
        val: "7a8393312872"
},

{
    url: "/xcaptcha/i/74ba520ad308/4ZV8r.png",
        val: "176f7cf53cbc"
},

{
    url: "/xcaptcha/i/74ba520ad308/5qR1Z.png",
        val: "8d34839e645f"
},

{
    url: "/xcaptcha/i/74ba520ad308/Dqa76.png",
        val: "e65082925fbf"
},

{
    url: "/xcaptcha/i/74ba520ad308/dZob6.png",
        val: "f4d765789a42"
},

{
    url: "/xcaptcha/i/74ba520ad308/0qO4r.png",
        val: "53e47165ecbd"
},

{
    url: "/xcaptcha/i/74ba520ad308/JZ91Z.png",
        val: "427455f031b7"
},

{
    url: "/xcaptcha/i/74ba520ad308/4Zp1q.png",
        val: "8db81b090dcc"
},

]
var per_row = parseInt("4");

$(document).ready(function () {
    if (document.createStyleSheet){
        document.createStyleSheet("/xcaptcha/static/xcaptcha.css");
    }
    else {
        $("<link>", {
            rel: "stylesheet",
            href: "/xcaptcha/static/xcaptcha.css",
            type: "text/css",
            media: "screen"
        }).appendTo('head');
    }

    var box = $(".g-recaptcha");
    var divider = $("<hr>", {
        style: 'opacity:0;margin:0'
    });

    var example_box = $('<div>', {
        id: 'captcha-example',
    });
    var example_text = $('<p>', {
        html: 'Pick shapes similar to the above',
        class: 'captcha-item'
    });
    var example_pic = $('<img>', {
        src: "/xcaptcha/i/74ba520ad308/LZgN6.png",
        class: 'captcha-item',
    });
    example_box.append(example_pic);
    example_box.append(example_text);
    box.append(example_box);


    pics.forEach(function (pic, num) {
        var form_row = $('<div>', {
            class: 'form-row captcha-item',
            id: 'captcha-block'  + num,
            style: 'display:inline-block',
        });
        var label = $('<label>', {
            for: 'captcha-pic' + num,
            class: 'captcha-item',
        });
        var img = $('<img>', {
            src: pic.url,
            class: 'captcha-item',
        });
        var checkbox = $('<input>', {
            type: 'checkbox',
            id: 'captcha-pic' + num,
            name: 'answer[]',
            value: pic.val,
            class: 'captcha-item',
        });
        checkbox.css('display', 'none');

        form_row.append(checkbox);
        label.append(img);
        form_row.append(label);
        box.append(form_row);

        if ((num+1) % per_row == 0 ) {
            box.append(divider.clone());
        }
    });

    $('<button>', {
        type: 'button',
        id: 'captcha-submit',
        html: 'Submit',
        class: 'btn btn-light captcha-item',
    }).appendTo(box);

    $('#captcha-submit,#submit_btn,#loginbtn').click(function (e) {
        e.preventDefault();
        var answer = [];
        $('input[id^="captcha-pic"]').each(function () {
            if ($(this).prop('checked')) {
                answer.push($(this).val())
            }
        });
        $('#g-recaptcha-response').remove();
        $('<textarea>', {
            name: 'g-recaptcha-response',
            id: 'g-recaptcha-response',
            text: '74ba520ad308_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});